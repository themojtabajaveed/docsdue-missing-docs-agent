"""Evidence previews: rendered at release time by the worker, in the sandbox, from the RELEASED bytes; served to staff only, audited, never to a client.
Part of: make test-preview. Real database, real worker, real sandbox (the scanner is the scriptable stand-in, as in test_intake_api.py)."""
import functools, hashlib, io, json, uuid
import pytest
from PIL import Image
import intake_fixtures as X
import mda_support as M
from intake import sandbox
from intake.formats import Verdict
from intake.sandbox import Limits, SandboxError
from intake.worker import preview_object_id
from mdb import seed
from mdb.store import LocalObjectStore
from test_isolation import TA, TB, A, A_JOB

H = lambda who="reviewer", practice="alder": M.bearer(seed.user_id(practice, who))
UP = f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads"


@pytest.fixture
def api(env): return env.client()


def send(api, data, name="doc.bin"):
    r = api.post(UP, params={"filename": name}, headers=H(), content=data)
    assert r.status_code == 202, r.text
    return r.json()["id"]


def upload(api, uid, tenant=TA, **kw): return api.get(f"/v1/tenants/{tenant}/uploads/{uid}", headers=H(**kw)).json()
def previews(api, uid, tenant=TA, **kw): return api.get(f"/v1/tenants/{tenant}/uploads/{uid}/previews", headers=H(**kw))
def page(api, uid, n, tenant=TA, **kw): return api.get(f"/v1/tenants/{tenant}/uploads/{uid}/previews/{n}", headers=H(**kw))


def png_of(resp) -> Image.Image:
    img = Image.open(io.BytesIO(resp.content)); img.load(); return img


def audit_actions(env, uid):
    c = env.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT action, detail FROM mda.audit_events WHERE entity_id = %s ORDER BY id", (uid,)); return cur.fetchall()
    finally: c.close()


# ---------------------------------------------------------------------------------------------- what a preview is
def test_a_clean_pdf_gets_one_png_per_page_served_inline_with_a_locked_down_response(env, api):
    uid = send(api, X.mini_pdf(pages=3), "statement.pdf")
    assert env.drain() == ["clean"]
    u = upload(api, uid)
    assert (u["state"], u["preview_status"], u["preview_pages"], u["preview_reason"]) == ("clean", "ready", 3, None)
    lst = previews(api, uid).json()
    assert lst["status"] == "ready" and [i["page"] for i in lst["items"]] == [1, 2, 3] and all(i["kind"] == "png" for i in lst["items"])
    r = page(api, uid, 2)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert r.headers["cache-control"] == "no-store" and r.headers["content-disposition"] == "inline"
    img = png_of(r)
    assert max(img.size) == 1600 and img.size == (lst["items"][1]["width"], lst["items"][1]["height"])
    assert not r.content.startswith(b"%PDF") and b"/Type /Page" not in r.content, "a preview is pixels, never the PDF"


def test_viewing_a_preview_is_audited_and_a_missing_page_is_not(env, api):
    uid = send(api, X.mini_pdf(pages=1))
    env.drain()
    assert page(api, uid, 1).status_code == 200
    assert page(api, uid, 2).status_code == 404
    assert [a for a in audit_actions(env, uid) if a[0] == "object.preview"] == [("object.preview", {"page": 1})]


def test_previews_stop_at_twenty_pages_and_page_numbers_are_bounded(env, api):
    uid = send(api, X.mini_pdf(pages=20))
    env.drain()
    assert upload(api, uid)["preview_pages"] == 20 and len(previews(api, uid).json()["items"]) == 20
    assert page(api, uid, 21).status_code == 422 and page(api, uid, 0).status_code == 422


def test_a_giant_page_is_scaled_down_to_the_pixel_cap(env, api):
    uid = send(api, X.mini_pdf(pages=1, mediabox=b"0 0 14400 9000"))
    assert env.drain() == ["clean"]
    img = png_of(page(api, uid, 1))
    assert img.size[0] == 1600 and img.size[1] <= 1600


def test_image_previews_carry_no_metadata_and_nothing_appended_to_the_original(env, api):
    from PIL import PngImagePlugin
    meta = PngImagePlugin.PngInfo(); meta.add_text("Comment", "SECRET-MARKER-123"); meta.add_text("Author", "SECRET-MARKER-123")
    b = io.BytesIO(); Image.new("RGB", (300, 200), (10, 200, 30)).save(b, "PNG", pnginfo=meta)
    uid = send(api, b.getvalue(), "photo.png")
    assert env.drain() == ["clean"]
    r = page(api, uid, 1)
    assert r.status_code == 200 and b"SECRET-MARKER-123" not in r.content and b"tEXt" not in r.content and b"iTXt" not in r.content
    assert png_of(r).size == (300, 200)


def test_a_jpeg_preview_is_a_fresh_png_with_the_exif_orientation_applied_and_no_exif(env, api):
    img = Image.new("RGB", (120, 60), (90, 90, 200))
    exif = Image.Exif(); exif[0x0112] = 6; exif[0x010E] = "SECRET-MARKER-456"           # Orientation: rotate 90 CW; ImageDescription
    b = io.BytesIO(); img.save(b, "JPEG", exif=exif.tobytes(), quality=85)
    uid = send(api, b.getvalue(), "receipt.jpg")
    assert env.drain() == ["clean"]
    r = page(api, uid, 1)
    assert r.content.startswith(b"\x89PNG") and b"Exif" not in r.content and b"SECRET-MARKER-456" not in r.content
    assert png_of(r).size == (60, 120), "the picture is shown the right way up"


def test_a_csv_preview_is_bounded_neutralised_rows_as_json(env, api):
    rows = [["date", "description", "amount"], ["2025-04-01", "=HYPERLINK(\"http://x\",\"pay\")", "-12.50"], ["2025-04-02", "@SUM(A1:A9)", "3"],
            ["2025-04-03", "x" * 500, "+cmd|' /C calc'!A0"]] + [[f"r{i}", "ok", str(i)] for i in range(80)]
    data = ("\n".join(",".join(f'"{c.replace(chr(34), chr(34) * 2)}"' for c in r) for r in rows) + "\n").encode()
    uid = send(api, data, "bank.csv")
    assert env.drain() == ["clean"]
    assert previews(api, uid).json()["items"][0]["kind"] == "rows"
    r = page(api, uid, 1)
    assert r.status_code == 200 and r.headers["content-type"] == "application/json"
    body = json.loads(r.content)
    assert len(body["rows"]) == 50 and body["truncated"] is True
    assert body["rows"][1][1].startswith("'=") and body["rows"][2][1].startswith("'@") and body["rows"][3][2].startswith("'+")
    assert body["rows"][1][2] == "-12.50", "a plain amount stays a number"
    assert len(body["rows"][3][1]) == 200


def test_a_wide_csv_preview_is_cut_to_fifty_columns(env, api):
    uid = send(api, X.csv_rows(5, cols=150), "wide.csv")
    assert env.drain() == ["clean"]
    body = json.loads(page(api, uid, 1).content)
    assert all(len(r) == 50 for r in body["rows"]) and body["truncated"] is True


# ---------------------------------------------------------------------------------------------- a preview never holds a file back
@pytest.mark.parametrize("fault,reason", [
    (lambda d: (_ for _ in ()).throw(SandboxError("crashed", "test")), "preview_sandbox_unavailable"),
    (lambda d: (Verdict(False, reason="too_complex", detail="test"), []), "preview_too_complex"),
    (lambda d: (Verdict(False, reason="preview_failed", detail="test"), []), "preview_failed"),
], ids=["sandbox_down", "too_complex", "render_failed"])
def test_a_preview_failure_leaves_the_file_clean_and_downloadable(env, api, fault, reason):
    uid = send(api, X.mini_pdf(pages=2))
    assert env.drain(preview=fault) == ["clean"]
    u = upload(api, uid)
    assert (u["state"], u["preview_status"], u["preview_pages"], u["preview_reason"]) == ("clean", "unavailable", None, reason)
    assert api.get(f"/v1/tenants/{TA}/objects/{u['released_object_id']}", headers=H()).status_code == 200
    assert previews(api, uid).json()["items"] == [] and page(api, uid, 1).status_code == 404


def test_a_render_that_exhausts_its_limits_is_too_complex_not_a_crash(env, api):
    uid = send(api, X.mini_pdf(pages=20))
    tight = functools.partial(sandbox.preview, limits=Limits(memory_bytes=64 * 1024 * 1024, cpu_seconds=1, wall_seconds=1.0))
    assert env.drain(preview=tight) == ["clean"]
    u = upload(api, uid)
    assert u["state"] == "clean" and u["preview_status"] == "unavailable" and u["preview_reason"] in ("preview_too_complex", "preview_sandbox_unavailable")


def test_the_renderer_only_ever_sees_the_released_bytes(env, api):
    """A CSV with a formula cell: the released copy differs from the original (neutralised), so this tells the two apart."""
    seen = []
    original = b'date,payee,amount\n2025-04-07,"=HYPERLINK(""http://x.test"")",-12.50\n'
    uid = send(api, original, "bank.csv")
    assert env.drain(preview=lambda d: seen.append(d) or sandbox.preview(d)) == ["clean"]
    released = api.get(f"/v1/tenants/{TA}/objects/{upload(api, uid)['released_object_id']}", headers=H()).content
    assert seen == [released] and released != original


def test_a_preview_rendered_twice_after_a_crash_keeps_what_was_stored_first(env, api):
    """A worker wrote the preview objects and died before its transaction: the retry renders again, finds the objects there, and records THEIR hash."""
    uid = send(api, X.mini_pdf(pages=1))
    stale = X.png()
    LocalObjectStore(env.store_dir).put(uuid.UUID(str(TA)), preview_object_id(uuid.UUID(uid), 1), stale)
    assert env.drain() == ["clean"]
    r = page(api, uid, 1)
    assert r.status_code == 200 and r.content == stale
    assert previews(api, uid).json()["items"][0]["size_bytes"] == len(stale)


def test_tampered_preview_bytes_are_refused_not_served(env, api):
    uid = send(api, X.mini_pdf(pages=1))
    env.drain()
    path = env.store_dir / str(TA) / str(preview_object_id(uuid.UUID(uid), 1))
    path.chmod(0o600); path.write_bytes(X.png())
    r = page(api, uid, 1)
    assert r.status_code == 500 and r.json()["error"] == "object_corrupt"
    assert not [a for a in audit_actions(env, uid) if a[0] == "object.preview"]


# ---------------------------------------------------------------------------------------------- who may see it
def test_another_practice_cannot_list_or_view_a_preview(env, api):
    uid = send(api, X.mini_pdf(pages=1))
    env.drain()
    for path in (f"/v1/tenants/{TB}/uploads/{uid}/previews", f"/v1/tenants/{TB}/uploads/{uid}/previews/1"):
        assert api.get(path, headers=H("reviewer", "brindle")).status_code == 404
    for path in (f"/v1/tenants/{TA}/uploads/{uid}/previews", f"/v1/tenants/{TA}/uploads/{uid}/previews/1"):
        assert api.get(path, headers=H("reviewer", "brindle")).status_code in (403, 404)
    assert not [a for a in audit_actions(env, uid) if a[0] == "object.preview"]


def test_previews_are_immutable_and_only_the_worker_writes_them(env, api):
    uid = send(api, X.mini_pdf(pages=1))
    env.drain()
    c = env.conn("mda_service")
    try:
        with c.cursor() as cur:
            with pytest.raises(Exception): cur.execute("UPDATE mda.document_previews SET width = 1 WHERE upload_id = %s", (uid,))
    finally: c.close()


def test_the_preview_bytes_match_the_recorded_hash(env, api):
    uid = send(api, X.mini_pdf(pages=2))
    env.drain()
    c = env.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT id, sha256, size_bytes FROM mda.document_previews WHERE upload_id = %s ORDER BY page", (uid,)); got = cur.fetchall()
    finally: c.close()
    assert len(got) == 2
    for pid, sha, size in got:
        data = (env.store_dir / str(TA) / str(pid)).read_bytes()
        assert hashlib.sha256(data).hexdigest() == sha and len(data) == size


def test_previews_are_isolated_by_the_database_not_only_by_the_api(env, api):
    from test_isolation import db
    uid = send(api, X.mini_pdf(pages=1))
    env.drain()
    q = "SELECT count(*) FROM mda.document_previews WHERE upload_id = %s"
    assert db(env, q, (uid,), actor=seed.user_id(A, "reviewer"), tenant=TA) == ("rows", [(1,)])
    assert db(env, q, (uid,), actor=seed.user_id("brindle", "admin"), tenant=TB) == ("rows", [(0,)]), "another practice's staff see no preview row"
    assert db(env, q, (uid,), actor=seed.user_id("brindle", "admin"), tenant=TA) == ("rows", [(0,)]), "claiming the other tenant does not help"


def test_a_preview_view_can_only_be_audited_for_a_preview_that_exists_in_the_tenant(env, api):
    from test_isolation import db
    uid = send(api, X.mini_pdf(pages=1))
    env.drain()
    rev = seed.user_id(A, "reviewer")
    assert db(env, "SELECT mda.audit_preview(%s, 1)", (uid,), actor=rev, tenant=TA, rollback=True)[0] == "rows"
    assert db(env, "SELECT mda.audit_preview(%s, 2)", (uid,), actor=rev, tenant=TA) == ("error", "42501"), "no page 2"
    assert db(env, "SELECT mda.audit_preview(%s, 1)", (str(uuid.uuid4()),), actor=rev, tenant=TA) == ("error", "42501")
    assert db(env, "SELECT mda.audit_preview(%s, 1)", (uid,), actor=seed.user_id("brindle", "admin"), tenant=TB) == ("error", "42501"), "not in that tenant"


def test_the_renderer_neutralises_csv_cells_itself_even_when_given_raw_bytes():
    """Defence in depth: the worker passes the already-neutralised released copy, but the renderer does not rely on that."""
    v, pages = sandbox.preview(b'a,b\n=1+1,"@SUM(A1)"\n+cmd,-12.50\n')
    rows = json.loads(pages[0]["data"])["rows"]
    assert v.ok and rows == [["a", "b"], ["'=1+1", "'@SUM(A1)"], ["'+cmd", "-12.50"]]
