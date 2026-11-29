"""The hands-on sample demo's rules over HTTP, without a database (docsdue/sample-only-hands-on). Part of: make test-public.

Proves: the demo's banner is exactly the agreed sentence and nothing else; the upload control is a plain button that accepts no file and gives
exactly the agreed answer, and the site refuses an uploaded file on every path; every route of the staff API is blocked on the public site
(any write is refused before it is read, and a read answers only the recorded sample data); and the site has no email transport."""
import json, pathlib, re, uuid
import pytest
from fastapi.testclient import TestClient
from public import app as P, pages
from public.settings import Settings

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAP = json.loads((ROOT / "src/public/demo_snapshot/index.json").read_text())
T = SNAP["tenant_id"]
OTHER = "00000000-0000-4000-8000-0000000000aa"


class Store:
    def __init__(self): self.rows = []
    def __call__(self, *a, **k): self.rows.append(a); return "00000000-0000-4000-8000-000000000001"


def site():
    st = Store()
    app = P.create_public_app(Settings(database_url="postgresql://fake.invalid/db", operator_name="Example Operator (test)",
                                       contact_email="privacy@example.test", form_secret=b"k" * 32), store=st)
    return TestClient(app, raise_server_exceptions=False), st


def test_the_banner_is_exactly_the_agreed_sentence_and_nothing_else():
    assert pages.DEMO_BANNER == "Interactive demo using sample data. Changes reset. No real documents or emails."
    c, _ = site()
    html = c.get("/demo").text
    banners = re.findall(r'<p class="demo-banner"[^>]*>(.*?)</p>', html, re.S)
    assert banners == [pages.DEMO_BANNER], banners
    assert 'role="region" aria-label="About this demo"' in html


def test_the_upload_control_accepts_no_file_and_says_exactly_how_to_try_your_own():
    assert pages.UPLOAD_REFUSAL == "To try it with your own files, contact us."
    c, st = site()
    html = c.get("/demo").text
    assert not re.search(r'<input[^>]*type\s*=\s*["\']?file', html, re.I) and "multipart" not in html.lower(), "no file input, no upload form"
    button = re.search(r'<button type="button" id="demo-upload"[^>]*>Upload documents</button>', html)
    assert button and f'data-refusal="{pages.UPLOAD_REFUSAL}"' in button.group(0), "a plain button carrying the agreed answer"
    js = (ROOT / "src/api/static/review/app.js").read_text()
    assert 'type: "file"' not in js and "FileReader" not in js and ".files" not in js, "the screen never reads a file"
    jid = SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]["items"][0]["id"]
    files = {"file": ("statement.pdf", b"%PDF-1.4 synthetic", "application/pdf")}
    for path in ("/demo", "/upload", f"/u/{uuid.uuid4()}", f"/v1/tenants/{T}/uploads", f"/v1/tenants/{T}/jobs/{jid}/uploads", f"/v1/tenants/{T}/jobs/{jid}/link-uploads"):
        r = c.post(path, files=files)
        assert r.status_code in (403, 404, 405), (path, r.status_code)
        assert "set-cookie" not in r.headers
    assert st.rows == [], "nothing was stored"


def staff_routes() -> list[tuple[str, str]]:
    """Every (method, path) the staff API declares (src/api/app.py), read from its source: the public site must serve none of them."""
    src = (ROOT / "src/api/app.py").read_text()
    out = re.findall(r'@app\.(get|post|put|patch|delete)\(\s*"([^"]+)"', src)
    assert len(out) > 30, "the staff API's routes were found"
    return [(m.upper(), p) for m, p in out if p not in ("/healthz", "/readyz")]     # the two health checks are the site's own, not the staff API's


def fill(path: str, tenant: str) -> str:
    jid = SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]["items"][0]["id"]
    return re.sub(r"\{(\w+)(:[^}]*)?\}", lambda m: tenant if m.group(1) == "tid" else jid if m.group(1) == "jid" else str(uuid.uuid4()), path)


@pytest.mark.parametrize("method,path", staff_routes())
def test_every_staff_api_route_is_blocked_on_the_public_site(method, path):
    c, st = site()
    for tenant in (T, OTHER):
        url = fill(path, tenant)
        r = c.request(method, url, json={"reason": "synthetic", "action": "accept"} if method != "GET" else None)
        if method != "GET":
            assert r.status_code in (403, 404, 405), (method, url, r.status_code)
            if url.startswith("/v1/"): assert r.status_code == 403 and r.json()["error"] == "demo_read_only", (method, url)
        elif tenant == OTHER or not url.startswith("/v1/tenants/"):
            assert r.status_code == 404 or (url == "/v1/me" and r.status_code == 200), (method, url, r.status_code)
        else:
            assert r.status_code == 404 or url in SNAP["responses"], f"{url}: a read answers only what was recorded in the sample data"
    assert st.rows == []


def test_the_demo_cannot_write_anywhere_and_has_no_email_transport():
    c, st = site()
    for m in ("POST", "PUT", "PATCH", "DELETE"):
        assert c.request(m, f"/v1/tenants/{T}/queue", json={}).status_code == 403
        assert c.request(m, "/demo").status_code == 405
    src = "\n".join(p.read_text() for p in (ROOT / "src/public").rglob("*.py"))
    assert not re.search(r"smtplib|\bdispatch\b|import transport|from dispatch|sendmail|outbox|mail_provider", src), "the public site has no way to send email"
    assert st.rows == []


# ============================================================================================ the sample cases (docsdue/sample-only-hands-on)
def manifest_rows():
    import csv
    return list(csv.DictReader((ROOT / "docs/sample_demo/docsdue-fixture-test-manifest.csv").open(newline="")))


def test_every_manifest_row_is_built_from_its_fixture_or_listed_with_its_reason():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import sample_cases as SC
    rows = manifest_rows()
    assert len(rows) == 28 and [r["id"] for r in rows] == [f"DD-{i:02d}" for i in range(1, 29)]
    built = {c["id"] for c in SNAP["cases"]}
    assert built | set(SNAP["not_built"]) == {r["id"] for r in rows} and not built & set(SNAP["not_built"]), "every row is either built or listed, never both"
    assert len(built) == 21 and sorted(SNAP["not_built"]) == ["DD-08", "DD-09", "DD-22", "DD-24", "DD-25", "DD-26", "DD-27"]
    assert all(len(why) > 40 for why in SNAP["not_built"].values()), "each row left out says why"
    assert SNAP["not_built"] == SC.NOT_BUILT
    for case in SC.cases():
        rec = SNAP["responses"][f"/v1/tenants/{T}/jobs/{next(c['job_id'] for c in SNAP['cases'] if c['id'] == case.id)}/requirements"]["json"]
        exp = case.expected()
        key = lambda r: {i["key"]: (i["state"], sorted(i["reasons"]), sorted(p for c in i.get("candidates") or [] for p in c.get("problems") or [])) for i in r["items"]}
        assert key(rec) == key(exp), f"{case.id}: what the demo shows is the engine's own answer for the fixture (states, reasons, each document's problems)"
        assert case.template.content["period_kind"] == "vat_quarter", f"{case.id}: no tax-year or calendar-year case"


def test_the_one_known_limit_case_is_labelled_and_carries_the_scenarios_own_note():
    from requirements import safety
    limit = next(s for s in safety.scenarios() if s.name == "checked_but_wrong_value")
    labelled = [c for c in SNAP["cases"] if c["known_limit"]]
    assert [c["id"] for c in labelled] == ["DD-28"] and labelled[0]["known_limit"] == limit.known_limit and labelled[0]["group"] == "labelled known limit"
    c, _ = site()
    served = c.get("/demo/cases.json").json()
    assert served["cases"] == SNAP["cases"] and served["not_built"] == SNAP["not_built"] and "PROPOSED ONLY" in served["status"]


def test_every_recorded_step_is_a_real_api_answer_and_every_contact_cannot_receive_mail():
    for case in SNAP["cases"]:
        assert case["contact_email"].endswith(".example.test"), "a reserved domain: it cannot receive mail"
        nodes = case["tree"]["nodes"]
        assert nodes["r"]["parent"] is None and all(n["parent"] in nodes for k, n in nodes.items() if k != "r")
        for key, n in nodes.items():
            if key == "r" or "error" in n: continue
            assert "/queue-row" in n["keys"], (case["id"], key)
            for path in n["keys"]:
                assert f"/v1/tenants/{T}/sample/{case['job_id']}/{key}{path}" in SNAP["responses"], (case["id"], key, path)
    addresses = set(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", json.dumps(SNAP)))      # item keys like bank_statements@current have no dot
    assert addresses and all(a.endswith(".example.test") for a in addresses), sorted(a for a in addresses if not a.endswith(".example.test"))
    for k, v in SNAP["responses"].items():
        if k.endswith("/drafts") and "json" in v:
            for d in v["json"].get("items", []): assert d["recipient"].endswith(".example.test"), k


def test_the_copy_names_21_common_scenarios_and_never_claims_more():
    """The pages say what the sample is (21 cases of common document-checking scenarios, on sample data, not live) and never overclaim:
    not "everything" or "every case", never production-ready, never that the product or the demo sends email."""
    c, _ = site()
    text = " ".join(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c.get(p).text)) for p in ("/", "/trust", "/privacy", "/pilot", "/demo"))
    for must in ("common document-checking scenarios", "21 made-up cases", "hands-on demo on sample data", "nothing is saved or sent", "never sends email",
                 "not every situation a practice meets", "labelled as a known limit"):
        assert must in text, must
    for never in (r"\beverything\b", r"\bevery (case|scenario|document type|situation)\b(?! a practice meets)", r"\ball (cases|scenarios)\b", r"\bany document\b",
                  r"(?<!not )production-ready", r"(?<!never )sends? (an )?emails?\b(?! from)", r"\blive data\b", r"\bcomplete coverage\b"):
        hits = [m.group(0) for m in re.finditer(never, text, re.I)]
        assert not hits, (never, hits)
    trust = c.get("/trust").text
    assert all(f"<strong>{x['id']}</strong>" in trust for x in SNAP["cases"]) and "7 more scenarios from the same list are not in the sample yet" in trust
    assert "DD-08" not in trust and "Labelled known limit." in trust
