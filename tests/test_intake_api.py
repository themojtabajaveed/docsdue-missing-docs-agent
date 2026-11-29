"""Upload-to-decision through the real API, the real worker and the real sandbox, on a real database. Part of: make test-intake.
The scanner is a scriptable stand-in here (the real ClamAV is in tests/test_scanner_clamav.py). Writes the intake matrix evidence when
MDA_INTAKE_MATRIX_OUT is set: one row per fixture with the expected and observed outcome."""
import hashlib, inspect as pyinspect, json, os, pathlib, uuid
import pytest
import intake_fixtures as X
import mda_support as M
from intake import formats as F
from intake.quarantine import QuarantineWriter
from intake.worker import released_object_id
from mdb import seed
from mdb.store import LocalObjectStore
from test_isolation import TA, TB, A, A_JOB

REV = seed.user_id(A, "reviewer")
H = lambda who="reviewer", practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
UP = f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads"
MATRIX = []


def post(api, data, name="upload.bin", headers=None, path=UP):
    return api.post(path, params={"filename": name}, headers={**H(), **(headers or {})}, content=data)


def status(api, uid, tenant=TA, who="reviewer"): return api.get(f"/v1/tenants/{tenant}/uploads/{uid}", headers=H(who)).json()


@pytest.fixture
def api(env): return env.client()


# ---------------------------------------------------------------------------------------------- every fixture, end to end
@pytest.mark.parametrize("name,factory,ok,reason", X.FIXTURES, ids=[f[0] for f in X.FIXTURES])
def test_every_fixture_reaches_its_outcome_through_the_api_and_the_worker(env, api, name, factory, ok, reason):
    data = factory()
    r = post(api, data)
    row = {"fixture": name, "expected": "clean" if ok else f"rejected:{reason}"}
    if r.status_code in (413, 422):                                     # refused at the door, before any byte is stored
        assert not ok and reason in ("too_large", "empty_file") and r.json()["error"] == reason
        assert not (env.quarantine_dir / str(TA)).exists() or not any((env.quarantine_dir / str(TA)).iterdir())
        MATRIX.append({**row, "observed": f"api:{r.status_code}:{r.json()['error']}", "layer": "api", "match": True}); return
    assert r.status_code == 202 and r.json()["state"] == "quarantined"
    uid = r.json()["id"]
    assert env.drain() == ["clean" if ok else f"rejected:{reason}"]
    u = status(api, uid)
    assert u["state"] == ("clean" if ok else "rejected") and u["reason"] == (None if ok else reason)
    assert u["message"] == ("Checked and accepted." if ok else F.REASONS[reason])
    objs = {o["id"] for o in api.get(f"/v1/tenants/{TA}/jobs/{A_JOB}/objects", headers=H()).json()["items"]}
    if ok:
        d = api.get(f"/v1/tenants/{TA}/objects/{u['released_object_id']}", headers=H())
        assert d.status_code == 200 and d.content == F.release(F.inspect(data), data) and u["released_object_id"] in objs
    else:
        assert u["released_object_id"] is None and str(released_object_id(uuid.UUID(uid))) not in objs, "a refused file is never downloadable"
        assert api.get(f"/v1/tenants/{TA}/objects/{released_object_id(uuid.UUID(uid))}", headers=H()).status_code == 404
    assert (env.quarantine_dir / str(TA) / uid).read_bytes() == data, "the original stays in quarantine as evidence"
    MATRIX.append({**row, "observed": u["state"] if ok else f"rejected:{u['reason']}", "layer": "worker", "match": True, "detected_type": u["detected_type"]})


def test_malware_is_rejected_with_its_signature_and_never_released(env, api):
    r = post(api, X.EICAR, "invoice.pdf")
    assert env.drain(M.FakeScanner(infected={X.EICAR})) == ["rejected:malware_detected"]
    u = status(api, r.json()["id"])
    assert (u["state"], u["reason"], u["released_object_id"]) == ("rejected", "malware_detected", None) and "blocked" in u["message"]
    c = env.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT scan_signature, scan_engine FROM mda.uploads WHERE id = %s", (u["id"],)); assert cur.fetchone() == ("Fake.Test-Signature", "FakeAV 1/1")
    finally: c.close()
    MATRIX.append({"fixture": "eicar_test_file", "expected": "rejected:malware_detected", "observed": "rejected:malware_detected", "layer": "worker", "match": True})


def test_scan_runs_before_the_parser_sees_the_bytes(env, api):
    """An infected file is refused by the scanner even when it is also a perfectly valid PDF: the sandboxed parser is never offered it."""
    pdf = X.mini_pdf()
    calls = []
    post(api, pdf)
    w = env.worker(M.FakeScanner(infected={pdf}), inspect=lambda d: calls.append(d) or (_ for _ in ()).throw(AssertionError("parser reached")))
    try: assert w.run_once() == "rejected:malware_detected" and calls == []
    finally: w.close()


def test_the_intake_matrix_is_complete_and_written(env):
    names = {r["fixture"] for r in MATRIX}
    assert names == {f[0] for f in X.FIXTURES} | {"eicar_test_file"}, "run the whole module: every fixture must have a row"
    assert all(r["match"] for r in MATRIX)
    out = os.environ.get("MDA_INTAKE_MATRIX_OUT")
    if out:
        pathlib.Path(out).write_text(json.dumps({"fixtures": len(MATRIX), "accepted": sum(r["observed"] == "clean" for r in MATRIX),
                                                 "refused": sum(r["observed"] != "clean" for r in MATRIX), "rows": sorted(MATRIX, key=lambda r: r["fixture"])}, indent=1) + "\n")


# ---------------------------------------------------------------------------------------------- the flow
def test_nothing_is_downloadable_until_it_is_clean(env, api):
    r = post(api, X.mini_pdf(), "a.pdf")
    uid = uuid.UUID(r.json()["id"]); oid = released_object_id(uid)
    assert api.get(f"/v1/tenants/{TA}/objects/{oid}", headers=H()).status_code == 404
    assert str(oid) not in {o["id"] for o in api.get(f"/v1/tenants/{TA}/jobs/{A_JOB}/objects", headers=H()).json()["items"]}
    assert not (env.store_dir / str(TA) / str(oid)).exists(), "quarantined bytes are not in the object store at all"
    env.drain()
    assert api.get(f"/v1/tenants/{TA}/objects/{oid}", headers=H()).status_code == 200


def test_the_same_bytes_sent_again_to_the_same_job_are_the_same_upload(env, api):
    data = X.png()
    first = post(api, data, "photo.png")
    again = post(api, data, "photo-retry.png")
    assert (first.status_code, again.status_code) == (202, 200) and first.json()["id"] == again.json()["id"]
    assert len(list((env.quarantine_dir / str(TA)).iterdir())) == 1 and env.drain() == ["clean"]
    assert post(api, data, "late-retry.png").json()["state"] == "clean", "a retry after processing gets the decided upload"


def test_the_same_file_in_another_job_is_a_duplicate_but_never_across_tenants(env, api):
    data = X.jpeg()
    a1 = post(api, data).json()["id"]
    a2 = post(api, data, path=f"/v1/tenants/{TA}/jobs/{seed.job_id(A, 'MP02', 1)}/uploads").json()["id"]
    b_job = seed.job_id("brindle", "FB01", 1)
    b1 = api.post(f"/v1/tenants/{TB}/jobs/{b_job}/uploads", params={"filename": "x.jpg"}, headers=H("reviewer", "brindle"), content=data).json()["id"]
    assert sorted(env.drain()) == sorted(["clean", "duplicate", "clean"])
    assert status(api, a1)["state"] == "clean"
    d = status(api, a2)
    assert (d["state"], d["duplicate_of"], d["released_object_id"]) == ("duplicate", a1, None) and "already received" in d["message"]
    assert api.get(f"/v1/tenants/{TB}/uploads/{b1}", headers=H("reviewer", "brindle")).json()["state"] == "clean", \
        "another practice's identical file is processed on its own: nothing reveals that the bytes exist elsewhere"


def test_formula_cells_are_neutralised_in_the_released_copy(env, api):
    data = b'payee,amount\n"=HYPERLINK(""http://x.test"",""pay"")",-12.50\n'
    u = post(api, data, "statement.csv").json()
    env.drain()
    u = status(api, u["id"])
    assert (u["detected_type"], u["formula_cells"]) == ("csv", 1)
    got = api.get(f"/v1/tenants/{TA}/objects/{u['released_object_id']}", headers=H()).content
    assert got.startswith(b"payee,amount\r\n\"'=HYPERLINK") and b",-12.50" in got, got
    assert (env.quarantine_dir / str(TA) / u["id"]).read_bytes() == data


def test_a_job_refuses_its_twenty_first_file_with_an_actionable_error(env, api):
    path = f"/v1/tenants/{TA}/jobs/{seed.job_id(A, 'QC03', 1)}/uploads"
    for i in range(20): assert post(api, f"a,b\n{i},x\n".encode(), path=path).status_code == 202
    r = post(api, b"a,b\n99,x\n", path=path)
    assert r.status_code == 409 and r.json()["error"] == "too_many_files" and "20 files" in r.json()["message"]


def test_status_is_visible_to_every_member_and_to_no_one_else(env, api):
    uid = post(api, X.mini_pdf()).json()["id"]
    assert api.get(f"/v1/tenants/{TA}/uploads/{uid}", headers=H("readonly")).status_code == 200
    assert api.get(f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads", headers=H("readonly")).json()["items"][0]["id"] == uid
    assert post(api, X.png(), headers=H("readonly")).status_code == 403
    for hdr, url in ((H("admin", "brindle"), f"/v1/tenants/{TB}/uploads/{uid}"), (H("admin", "brindle"), f"/v1/tenants/{TA}/uploads/{uid}"),
                     (H("revoked"), f"/v1/tenants/{TA}/uploads/{uid}"), (H("admin", "brindle"), f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads"), ({}, f"/v1/tenants/{TA}/uploads/{uid}")):
        r = api.get(url, headers=hdr)
        assert r.status_code in (401, 403, 404) and uid not in r.text, (url, r.status_code)


def test_needs_attention_is_visible_and_says_the_file_is_held(env, api):
    uid = post(api, X.mini_pdf()).json()["id"]
    down = M.FakeScanner(down=True)
    assert env.drain(down, backoff_base=0) == ["retry:scan_unavailable"] * 5 + ["dead:scan_unavailable"], "bounded retries, then a visible state"
    assert down.calls == 6
    u = status(api, uid)
    assert (u["state"], u["reason"]) == ("needs_attention", "scan_unavailable") and "held safely" in u["message"] and u["released_object_id"] is None


# ---------------------------------------------------------------------------------------------- the API process never reads quarantined bytes
def test_the_api_holds_a_write_only_quarantine_and_never_parses_files():
    src = pathlib.Path(pyinspect.getsourcefile(__import__("api.app", fromlist=["x"]))).read_text()
    assert "quarantine.get" not in src and "QuarantineWriter(" in src
    for banned in ("intake.formats", "intake.sandbox", "intake.worker", "pypdf", "PIL", "import csv"):
        assert banned not in src, f"the API must not parse uploads ({banned})"
    w = QuarantineWriter(LocalObjectStore(pathlib.Path("/tmp") / f"q-{uuid.uuid4().hex}"))
    assert not hasattr(w, "get") and not hasattr(w, "_get")
    with pytest.raises(AttributeError): w.get = lambda *a: b""
    with pytest.raises(TypeError): M.create_app(None, None, None, None, LocalObjectStore(pathlib.Path("/tmp") / f"q-{uuid.uuid4().hex}"))
