"""Client upload links over HTTP: the staff link API and the client page (/u/<token>), through the real app, the real database and the real worker.
Part of: make test-links. Browser behaviour and accessibility are tested separately (tests/test_upload_page_browser.py)."""
import hashlib, html, io, logging, re, uuid
import pytest
import intake_fixtures as X
import mda_support as M
from mdb import seed
from test_isolation import TA, TB, A, A_JOB

H = lambda who="reviewer", practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
LINKS = f"/v1/tenants/{TA}/jobs/{A_JOB}/links"


@pytest.fixture
def api(env): return env.client(link_cookie_secure=False)


def new_link(api, **body):
    r = api.post(LINKS, headers=H(), json=body)
    assert r.status_code == 201, r.text
    return r.json()


def send(api, path, files, cookies=None):
    """POST a real multipart form like a browser would: [(filename, bytes, content_type)]."""
    return api.post(path + "/files", files=[("files", (n, d, t)) for n, d, t in files], cookies=cookies or {}, follow_redirects=False)


# ---------------------------------------------------------------------------------------------- staff side
def test_creating_a_link_shows_the_token_once_and_never_again(api, env):
    link = new_link(api)
    token = link["url_path"].split("/u/")[1]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token) and link["access_code"] is None and link["max_files"] == 20 and link["status"] == "active"
    listed = api.get(LINKS, headers=H()).json()["items"]
    assert [l["id"] for l in listed] == [link["id"]] and token not in str(listed) and "url_path" not in listed[0]
    c = env.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT token_hash FROM mda.upload_links WHERE id = %s", (link["id"],))
            assert bytes(cur.fetchone()[0]) == hashlib.sha256(token.encode()).digest(), "only the hash is stored"
            cur.execute("SELECT count(*) FROM mda.audit_events WHERE detail::text LIKE %s", (f"%{token[:20]}%",))
            assert cur.fetchone()[0] == 0, "the token is not in the audit log"
    finally: c.close()


@pytest.mark.parametrize("body,status", [({"expires_in_days": 31}, 422), ({"expires_in_days": 0}, 422), ({"max_files": 21}, 422), ({"max_files": 0}, 422),
                                         ({"expires_in_days": 30, "max_files": 5}, 201), ({"anything": 1}, 422)])
def test_link_settings_are_bounded(api, body, status):
    assert api.post(LINKS, headers=H(), json=body).status_code == status


def test_the_default_link_size_is_the_jobs_remaining_capacity(api, env):
    for i in range(3): api.post(f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads", params={"filename": "a.csv"}, headers=H(), content=f"a,b\n{i},x\n".encode())
    assert new_link(api)["max_files"] == 17
    r = api.post(LINKS, headers=H(), json={"max_files": 18})
    assert r.status_code == 409 and "17" in r.json()["message"]


def test_who_may_create_list_and_revoke(api):
    assert api.post(LINKS, headers=H("readonly"), json={}).status_code == 403
    assert api.post(LINKS, headers=H("admin", "brindle"), json={}).status_code == 404
    link = new_link(api)
    assert api.get(LINKS, headers=H("readonly")).status_code == 200
    assert api.post(f"/v1/tenants/{TA}/links/{link['id']}/revoke", headers=H("readonly")).status_code == 403
    assert api.post(f"/v1/tenants/{TB}/links/{link['id']}/revoke", headers=H("admin", "brindle")).status_code == 404
    r = api.post(f"/v1/tenants/{TA}/links/{link['id']}/revoke", headers=H())
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    assert api.post(f"/v1/tenants/{TA}/links/{link['id']}/revoke", headers=H()).status_code == 404, "revoking twice finds nothing to revoke"


def test_an_access_code_is_eight_easy_characters_shown_once(api):
    codes = [new_link(api, access_code=True, max_files=1)["access_code"] for _ in range(25)]     # 200 characters: a look-alike would show up
    assert all(re.fullmatch(r"[A-HJKMNP-Z2-9]{8}", c) for c in codes), codes
    assert len(set(codes)) == 25
    listed = str(api.get(LINKS, headers=H()).json())
    assert not any(c in listed for c in codes)


# ---------------------------------------------------------------------------------------------- the client page
def test_the_page_shows_the_practice_and_period_only(api):
    path = new_link(api)["url_path"]
    r = api.get(path)
    assert r.status_code == 200 and "Send documents to Alder Row Accountancy (SYNTHETIC)" in r.text and "6 April 2024 to 5 April 2025" in r.text
    for secret in ("Fenwick", "Year end", "FB01", "[alder]"): assert secret not in r.text, f"the page must not reveal {secret}"
    assert r.headers["content-security-policy"].startswith("default-src 'none'; style-src 'self'") and "script-src" not in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    assert "noindex" in r.headers["x-robots-tag"] and "<script" not in r.text


def test_unknown_expired_revoked_and_malformed_links_get_the_same_page(api, env):
    revoked = new_link(api)
    api.post(f"/v1/tenants/{TA}/links/{revoked['id']}/revoke", headers=H())
    c = env.admin()
    try:
        expired = new_link(api, expires_in_days=1)
        c.autocommit = True
        with c.cursor() as cur:                                            # age the link by a day without touching its (immutable) expiry: superuser, triggers off
            cur.execute("ALTER TABLE mda.upload_links DISABLE TRIGGER USER")
            cur.execute("UPDATE mda.upload_links SET expires_at = now() - interval '1 minute', created_at = now() - interval '1 day' WHERE id = %s", (expired["id"],))
            cur.execute("ALTER TABLE mda.upload_links ENABLE TRIGGER USER")
    finally: c.close()
    pages = [api.get(p) for p in (revoked["url_path"], expired["url_path"], "/u/" + "A" * 43, "/u/short", "/u/" + "%3Cscript%3E" * 4)]
    assert {r.status_code for r in pages} == {404} and len({r.text for r in pages}) == 1 and "not valid any more" in pages[0].text


def test_a_client_sends_files_and_sees_each_state_in_words(api, env):
    path = new_link(api)["url_path"]
    r = send(api, path, [("receipt.pdf", X.mini_pdf(), "application/pdf"), ("photo.jpg", X.jpeg(), "image/jpeg"), ("receipts.zip", X.zip_bytes(), "application/zip")])
    assert r.status_code == 303 and r.headers["location"] == path + "#received"
    page = api.get(path).text
    assert page.count("Being checked") == 3 and "Check again" in page
    assert sorted(env.drain()) == ["clean", "clean", "rejected:archive_refused"]
    page = api.get(path).text
    assert page.count("Accepted") == 2 and "Not accepted" in page and "Archives (ZIP" in page and "Check again" not in page
    c = env.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT count(*), count(DISTINCT upload_link_id) FROM mda.uploads WHERE job_id = %s AND upload_link_id IS NOT NULL", (str(A_JOB),))
            assert cur.fetchone() == (3, 1)
    finally: c.close()


def test_filenames_are_escaped_on_the_page(api):
    path = new_link(api)["url_path"]
    send(api, path, [('<img src=x onerror=alert(1)>.pdf', X.mini_pdf(), "application/pdf")])
    page = api.get(path).text
    assert "<img src=x" not in page and html.escape("<img src=x onerror=alert(1)>.pdf", quote=False) in page


def test_the_same_file_twice_is_received_once(api, env):
    path = new_link(api, max_files=3)["url_path"]
    send(api, path, [("a.pdf", X.mini_pdf(), "application/pdf")])
    r = send(api, path, [("a-again.pdf", X.mini_pdf(), "application/pdf")])
    assert r.status_code == 303 and api.get(path).text.count("Being checked") == 1
    assert "You can send 2 more files" in api.get(path).text


def test_limits_are_enforced_while_the_body_streams_in(api):
    path = new_link(api)["url_path"]
    r = send(api, path, [("big.pdf", b"%PDF-1.7\n" + b"0" * (20 * 1024 * 1024 + 10), "application/pdf")])
    assert r.status_code == 413 and "over 20 MB" in r.text
    r = send(api, path, [(f"{i}.csv", f"a,b\n{i},x\n".encode(), "text/csv") for i in range(11)])
    assert r.status_code == 413 and "at most 10 files" in r.text and r.text.count("Being checked") == 10, "the first ten are kept"
    r = api.post(path + "/files", content=b"x" * 10, headers={"content-type": "multipart/form-data; boundary=zzz", "content-length": str(200 * 1024 * 1024)})
    assert r.status_code == 413
    r = api.post(path + "/files", content=b"not a form", headers={"content-type": "text/plain"})
    assert r.status_code == 400


def test_a_form_with_too_many_header_lines_is_refused(api):
    path = new_link(api)["url_path"]
    part = b"--b\r\n" + b"".join(b"X-%d: y\r\n" % i for i in range(50)) + b'Content-Disposition: form-data; name="files"; filename="a.csv"\r\n\r\na,b\r\n--b--\r\n'
    r = api.post(path + "/files", content=part, headers={"content-type": "multipart/form-data; boundary=b"})
    assert r.status_code == 400 and "could not read" in r.text


def test_an_empty_submission_asks_for_a_file(api):
    path = new_link(api)["url_path"]
    r = api.post(path + "/files", files=[("files", ("", b"", "application/octet-stream"))])
    assert r.status_code == 400 and "Choose at least one file" in r.text


def test_a_full_link_takes_no_more_files(api):
    path = new_link(api, max_files=2)["url_path"]
    send(api, path, [("a.csv", b"a,b\n1,x\n", "text/csv"), ("b.csv", b"a,b\n2,x\n", "text/csv")])
    page = api.get(path).text
    assert "received all the files it can take" in page and 'type="file"' not in page
    r = send(api, path, [("c.csv", b"a,b\n3,x\n", "text/csv")])
    assert r.status_code == 409


def test_a_link_revoked_after_the_page_was_opened_takes_nothing(api, env):
    link = new_link(api)
    api.get(link["url_path"])
    api.post(f"/v1/tenants/{TA}/links/{link['id']}/revoke", headers=H())
    r = send(api, link["url_path"], [("a.pdf", X.mini_pdf(), "application/pdf")])
    assert r.status_code == 404
    q = env.quarantine_dir / str(TA)
    assert not q.exists() or not list(q.iterdir()), "nothing reached the quarantine"


# ---------------------------------------------------------------------------------------------- the access code
def test_the_access_code_flow(api):
    link = new_link(api, access_code=True)
    path, code = link["url_path"], link["access_code"]
    r = api.get(path)
    assert r.status_code == 200 and "Enter your access code" in r.text and "Alder" not in r.text, "nothing about the practice before the code"
    assert send(api, path, [("a.pdf", X.mini_pdf(), "application/pdf")]).status_code == 200 and "Enter your access code" in api.get(path).text
    r = api.post(path + "/code", data={"code": "WRONGONE"}, follow_redirects=False)
    assert r.status_code == 400 and "not right" in r.text and "set-cookie" not in r.headers
    r = api.post(path + "/code", data={"code": code.lower()}, follow_redirects=False)
    assert r.status_code == 303
    ck = r.headers["set-cookie"]
    assert "HttpOnly" in ck and "SameSite=strict" in ck.replace("Strict", "strict") and f"Path={path}" in ck and "Max-Age=3600" in ck
    session = r.cookies.get("mda_link")
    assert "Send documents to Alder" in api.get(path, cookies={"mda_link": session}).text
    assert send(api, path, [("a.pdf", X.mini_pdf(), "application/pdf")], cookies={"mda_link": session}).status_code == 303


def test_five_wrong_codes_lock_the_link(api):
    link = new_link(api, access_code=True)
    outs = [api.post(link["url_path"] + "/code", data={"code": "NOPENOPE"}).status_code for _ in range(5)]
    assert outs == [400, 400, 400, 400, 403]
    r = api.post(link["url_path"] + "/code", data={"code": link["access_code"]})
    assert r.status_code == 403 and "locked" in r.text
    assert api.get(LINKS, headers=H()).json()["items"][0]["status"] == "locked"


def test_the_secure_cookie_flag_is_on_by_default(env):
    api = env.client()
    link = new_link(api, access_code=True)
    r = api.post(link["url_path"] + "/code", data={"code": link["access_code"]}, follow_redirects=False)
    assert "Secure" in r.headers["set-cookie"]


def test_the_token_never_reaches_the_logs(api, caplog):
    caplog.set_level(logging.DEBUG)
    link = new_link(api, access_code=True)
    token = link["url_path"].split("/u/")[1]
    api.get(link["url_path"]); api.post(link["url_path"] + "/code", data={"code": "WRONG"}); send(api, link["url_path"], [("a.pdf", X.mini_pdf(), "application/pdf")])
    text = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore")))      # the server's logs, not the test client's own
    assert "route=/u/{token}" in text and token not in text and link["access_code"] not in text
