"""The public site's legal pages and business details (compliance pass, session D). Part of: make test-public.

Proves: the privacy notice, terms, cookies and refunds pages are served like every other page (banner, safe headers, no cookie, nothing from
another origin) and say they are drafts until a solicitor has reviewed them; every page names who runs the site, where, how to reach them,
and links to the legal pages; the contact address, location and operator's name are each written once (src/public/business.py), so a swap
is one line and reaches every page; no business detail is invented (no postal address, company number, VAT number or phone number); the
privacy notice covers what UK GDPR Article 13 asks for, with consent as the pilot form's lawful basis, the hosting providers and their
locations, transfers, retention, rights and complaints; the pilot form asks only for name, firm, work email and a short message, plus a tick
box that says why; and no legal page claims what the product cannot back up. The display name is product.NAME and is never typed here."""
import html, pathlib, re, subprocess
import pytest
from fastapi.testclient import TestClient
import product
from public import app as P, business, legal, pages
from public.settings import Settings, from_env

ROOT = pathlib.Path(__file__).resolve().parents[1]
LEGAL = ("/privacy", "/terms", "/cookies", "/refunds", "/accessibility")
TITLES = {"/privacy": "Privacy notice", "/terms": "Terms of use", "/cookies": "Cookies", "/refunds": "Refunds", "/accessibility": "Accessibility"}
HTML = ("/", "/pilot", "/pilot/thanks", *LEGAL, "/no-such-page")


class Store:
    def __init__(self): self.rows = []
    def __call__(self, url, values, notice, per_day, total): self.rows.append((values, notice)); return "00000000-0000-4000-8000-000000000001"


class Clock:
    def __init__(self, t=1_800_000_000.0): self.t = t
    def __call__(self): self.t += 10; return self.t


def live(**env):
    """The site as it would start in production, with the pilot form switched on (it is off at launch): settings from the environment, the
    business details from business.py."""
    store = Store()
    s = from_env({"MDA_PUBLIC_DEMO": "1", "DATABASE_URL": "postgresql://fake.invalid/db", "DOCSDUE_FORM_SECRET": "k" * 40, "DOCSDUE_PILOT_FORM": "on", **env})
    return TestClient(P.create_public_app(s, store=store, clock=Clock()), raise_server_exceptions=False), store


def text(page: str) -> str:
    """The words a person reads: tags gone, spaces collapsed, and no space left before punctuation where a tag ended."""
    return re.sub(r" ([,.;:)])", r"\1", re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))).strip()


# ============================================================================================ served like every other page
def test_the_legal_pages_are_served_with_the_banner_safe_headers_and_no_cookie():
    c, _ = live()
    for path in LEGAL:
        r = c.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html"), path
        assert r.headers["content-security-policy"] == P.CSP and r.headers["x-frame-options"] == "DENY" and "set-cookie" not in r.headers, path
        page = r.text
        assert pages.BANNER in page and f"<title>{TITLES[path]} · {html.escape(product.NAME)}</title>" in page and f"<h1>{TITLES[path]}</h1>" in page, path
        assert not re.search(r"<script|\sstyle\s*=|\son[a-z]+\s*=", page, re.I), f"{path}: no script, inline style or handler"
        assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", page.replace('href="mailto:', 'href="x')), f"{path} loads nothing from another origin"
        assert f"Version {business.LEGAL_VERSION}." in text(page), path
        wip = re.search(r'<div class="wip" role="note">(.*?)</div>', page, re.S)
        assert wip and page.index(f"<h1>{TITLES[path]}</h1>") < wip.start() < page.index('<p class="muted">Version'), f"{path}: the work-in-progress banner sits right under the heading"
        assert text(wip.group(1)) == f"Work in progress. This page is a draft. It has not been reviewed by a solicitor, and it may change. Questions: {business.CONTACT_EMAIL}.", path


def test_the_work_in_progress_banner_goes_only_when_a_solicitor_has_reviewed_the_pages(monkeypatch):
    c, _ = live()
    monkeypatch.setattr(business, "LEGAL_REVIEWED", True)
    for path in LEGAL:
        page = c.get(path).text
        assert 'class="wip"' not in page and "Work in progress" not in text(page) and f"Version {business.LEGAL_VERSION}." in text(page), path
    for path in ("/", "/pilot", "/trust", "/demo"):
        assert 'class="wip"' not in c.get(path).text, f"{path}: the banner is for the legal pages only"


def test_the_privacy_notice_version_is_the_one_stored_with_each_request():
    c, store = live()
    token = re.search(r'name="t" value="([^"]+)"', c.get("/pilot").text).group(1)
    r = c.post("/pilot", data={"t": token, "website": "", "name": "Ada", "firm": "Lovelace & Co", "email": "ada@lovelace.example.test", "message": "", "consent": "yes"},
               follow_redirects=False)
    assert r.status_code == 303 and store.rows[0][1] == business.LEGAL_VERSION == pages.NOTICE_VERSION
    assert len(business.LEGAL_VERSION) <= 20, "it fits docsdue.pilot_requests.notice_version (db/public/0001_pilot_requests.sql)"


# ============================================================================================ who runs the site, in one place
def test_every_page_names_who_runs_the_site_where_and_how_to_reach_them_and_links_the_legal_pages():
    c, _ = live()
    for path in HTML:
        page = c.get(path).text
        foot = page[page.index("<footer"):page.index("</footer>")]
        t = text(foot)
        assert business.operated_by() in t and business.LOCATION in t and f'href="mailto:{business.CONTACT_EMAIL}"' in foot, path
        assert all(f'href="{href}"' in foot for href in LEGAL) and 'aria-label="Legal"' in foot, path
    c, _ = live(MDA_MAINTENANCE="1")
    assert business.operated_by() in text(c.get("/").text), "the maintenance page too"
    c, _ = live()
    demo = c.get("/demo").text
    foot = demo[demo.index('<footer class="foot">'):demo.index("</footer>")]
    assert all(f'href="{href}"' in foot for href in LEGAL), "the demo screen's footer links the legal pages too"


def tracked_files() -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()


def test_the_contact_address_location_and_operator_are_each_written_once():
    found = {v: [] for v in (business.CONTACT_EMAIL, business.LOCATION, business.OPERATOR_NAME)}
    for rel in tracked_files():
        if rel.startswith(("docs/", "artifacts/")) or rel.endswith(".md"): continue           # prose and past evidence are not configuration
        try: data = (ROOT / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError): continue
        for v in found:
            if v in data: found[v].append(rel)
    for v, files in found.items():
        assert files == ["src/public/business.py"], f"{v!r} is written in {files}: keep it only in src/public/business.py"


def test_a_change_to_the_business_details_is_one_line_and_reaches_every_page(monkeypatch):
    old = (business.CONTACT_EMAIL, business.LOCATION, business.OPERATOR_NAME)
    monkeypatch.setattr(business, "CONTACT_EMAIL", "hello@new-domain.example.test")
    monkeypatch.setattr(business, "LOCATION", "Testtown, Testland")
    monkeypatch.setattr(business, "OPERATOR_NAME", "Test Operator")
    c, _ = live()
    for path in (*HTML, "/demo"):
        page = c.get(path).text
        assert not any(v in page for v in old), f"{path} still shows an old business detail"
        if path != "/demo": assert "hello@new-domain.example.test" in page and "Testtown, Testland" in page and "Test Operator" in page, path
    t = text(c.get("/privacy").text)
    assert "operated by Test Operator, an individual based in Testtown, Testland" in t and "Contact: hello@new-domain.example.test" in t


def test_the_email_provider_named_in_the_privacy_notice_matches_the_contact_address(monkeypatch):
    assert business.CONTACT_EMAIL.lower().endswith("@gmail.com") == ("Gmail" in (business.EMAIL_PROVIDER or "")), \
        "change EMAIL_PROVIDER together with CONTACT_EMAIL: the privacy notice says who holds our emails"
    c, _ = live()
    t = text(c.get("/privacy").text)
    assert f"We reply to you from {business.CONTACT_EMAIL}" in t
    if business.EMAIL_PROVIDER is None:
        assert "held by the provider of that mailbox, under its own terms. That provider is not named here yet." in t, "a blank is said plainly, never guessed"
        assert not re.search(r"Google|Microsoft|Outlook|Zoho|Proton|Fastmail", t), "no provider is named while it is a blank"
    monkeypatch.setattr(business, "EMAIL_PROVIDER", "Example Mail Ltd")
    t = text(c.get("/privacy").text)
    assert "held by Example Mail Ltd, under its own terms" in t and "Example Mail Ltd may hold our emails with you outside the UK" in t


def test_the_operator_details_come_from_business_py_not_the_environment():
    env = {"MDA_PUBLIC_DEMO": "1", "DOCSDUE_OPERATOR_NAME": "Someone Else", "DOCSDUE_CONTACT_EMAIL": "other@example.test", "DATABASE_URL": "postgresql://h/d",
           "DOCSDUE_PILOT_FORM": "on"}
    s = from_env(env)
    assert (s.operator_name, s.contact_email) == (business.OPERATOR_NAME, business.CONTACT_EMAIL) and s.form_open
    for f in ("render.yaml", ".env.example"):
        assert not re.search(r"DOCSDUE_(OPERATOR_NAME|CONTACT_EMAIL|PROCESSORS)", (ROOT / f).read_text()), f"{f} still offers a setting that is no longer read"


def test_no_business_detail_is_invented():
    assert business.POSTAL_ADDRESS is None and business.VAT_NUMBER is None and business.COMPANY_NUMBER is None and business.UK_REPRESENTATIVE is None, \
        "blanks stay blank until the operator gives the real value"
    c, _ = live()
    for path in (*HTML, "/demo"):
        t = text(c.get(path).text)
        for never in (r"company (number|no\b)", r"registered (office|in england|number)", r"\bVAT (number|no\b|reg)", r"\bLtd\b", r"\bLimited\b", r"\bLLP\b",
                      r"(\+44|\+91|\b0\d{3,4})[\s\d]{6,}", r"\bpostcode\b", r"\bPO Box\b"):
            assert not re.search(never, t, re.I), f"{path}: {never}"
        emails = set(re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", t))
        assert emails <= {business.CONTACT_EMAIL}, f"{path} shows another address: {emails}"
    for path in ("/privacy", "/terms"):
        assert f"{product.NAME} is not a registered company" in text(c.get(path).text), path


# ============================================================================================ what the pages say
def test_the_privacy_notice_covers_what_article_13_asks_for():
    c, _ = live()
    t = text(c.get("/privacy").text)
    web, web_where = business.WEB_HOST
    db, db_where = business.DATABASE_HOST
    for must in (f"run by {business.operated_by()}, an individual based in {business.LOCATION}", "we are the controller", f"Contact: {business.CONTACT_EMAIL}",
                 "your name, your firm, your work email and anything you write in the message box", "only to reply to you about a possible pilot",
                 "Our lawful basis is your consent", "withdraw it at any time", "legitimate interests in keeping the site safe",
                 "do not store your IP address", f"{db}, in {db_where}: stores pilot requests in our database", f"{web}, in {web_where}: runs this website",
                 "held by the provider of that mailbox" if business.EMAIL_PROVIDER is None else f"held by {business.EMAIL_PROVIDER}", "outside the UK",
                 "has not recognised India as protecting personal data adequately", "European Economic Area",
                 "There is no fixed period yet, and nothing deletes a request automatically: a request is deleted only when the operator deletes it by hand",
                 "You can ask us to delete yours at any time", "a copy of the details", "correct them", "delete them", "restrict how we use them",
                 "common electronic format", "right to object", "We reply within one month", "acknowledge your complaint within 30 days",
                 "Information Commissioner's Office", "ico.org.uk", "no decision about you by automated means", "do not sell it or share it",
                 "This notice does not cover a pilot", "the version its sender saw"):
        assert must in t, must
    for never in (r"\bEU[- ]only\b", r"\bUK[- ]only\b", r"legitimate interests: replying",
                  r"\d+ months", r"kept for up to", r"then it is deleted", r"our emails about it"):    # no period or email deletion is promised that nothing enforces
        assert not re.search(never, t, re.I), never
    assert "The demo uses sample data only, and this site keeps nothing you do in it." in t and "keyboard-shortcut setting" in t


def test_hosting_is_stated_with_both_locations_on_the_privacy_and_cookie_pages():
    c, _ = live()
    for path in ("/privacy", "/cookies"):
        t = text(c.get(path).text)
        for v in (*business.WEB_HOST, *business.DATABASE_HOST):
            assert v in t, (path, v)
        assert not re.search(r"\b(EU|UK)[- ]only\b", t, re.I), path


def test_the_pilot_form_asks_only_for_name_firm_work_email_and_a_message_with_a_tick_box_that_says_why():
    c, _ = live()
    page = c.get("/pilot").text
    form = page[page.index("<form"):page.index("</form>")]
    names = re.findall(r'<(?:input|textarea|select)\b[^>]*\bname="([^"]+)"', form)
    assert sorted(names) == ["consent", "email", "firm", "message", "name", "t", "website"], names
    assert re.search(r'<input(?=[^>]*type="hidden")(?=[^>]*name="t")[^>]*>', form) and re.search(r'<div class="hp" aria-hidden="true">.*?name="website"', form, re.S), \
        "t is the time token and website the honeypot: neither is shown to a person, and neither is stored"
    box = re.search(r'<input id="consent"[^>]*>', form).group(0)
    assert 'type="checkbox"' in box and "checked" not in box and "required" in box, "an unticked box the visitor must tick"
    label = re.search(r'<label for="consent">(.*?)</label>', form, re.S).group(1)
    lt = text(label)
    for must in (product.NAME, "using my name, firm, work email and message only to reply to this pilot request", "withdraw this at any time"):
        assert must in lt, must
    assert 'href="/privacy"' in label
    token = re.search(r'name="t" value="([^"]+)"', page).group(1)
    r = c.post("/pilot", data={"t": token, "website": "", "name": "Ada", "firm": "Co", "email": "ada@x.example.test", "message": ""}, follow_redirects=False)
    assert r.status_code == 422 and "Tick to confirm you agree to us using these details to reply to you." in html.unescape(r.text)


def test_the_cookie_page_says_what_the_site_does_and_why_there_is_no_banner():
    c, _ = live()
    t = text(c.get("/cookies").text)
    for must in ("This site sets no cookies. The one thing it can store on your device is a setting you choose in the demo",
                 "keeps your choice (on or off) in its local storage, under the name mda.single-key-shortcuts", "Nothing is stored until you use the switch",
                 "No other page or setting uses your browser's local storage, session storage", "No analytics, tracking or advertising",
                 "Nothing from other websites", "__cf_bm", "strictly necessary", "Why there is no cookie banner"):
        assert must in t, must
    assert re.search(r'KEYS_PREF = "mda\.single-key-shortcuts"', (ROOT / "src/api/static/review/app.js").read_text()), "the page names the key the demo really uses"
    assert "stores nothing else on your device" not in t and "No page, the demo included" not in t
    for path in (*HTML, "/demo", "/static/public.css"):
        assert "set-cookie" not in c.get(path).headers, path


def test_the_accessibility_statement_says_how_it_was_tested_and_what_still_fails():
    c, _ = live()
    t = text(c.get("/accessibility").text)
    for must in ("WCAG) 2.2 at level AA", "does not meet all of it yet", f"Last tested on {legal.A11Y_TESTED}", "axe-core 4.10.3", "320, 390 and 1280 pixels",
                 "keyboard walk", "Automated checks cannot find every problem", "No one has tested the site with a screen reader", "only in Chromium",
                 f"email {business.CONTACT_EMAIL}", "another format"):
        assert must in t, must
    for where, what, sc in legal.A11Y_KNOWN:
        assert f"{where}: {what} ({sc})" in t, what
    open_findings = sorted({sc.split(" ")[0] for _, _, sc in legal.A11Y_KNOWN})
    assert open_findings == ["1.4.12"], \
        "the open findings of docs/compliance/ACCESSIBILITY_AUDIT.md: when one is fixed, remove it from the statement and from this list together"
    assert not re.search(r"fully (meets|accessible|compliant)|\bconforms\b|accessible to everyone|WCAG[- ]compliant", t, re.I)
    for fixed in ("cannot be switched off", "shows without its styles", "two-letter mark"):   # F1 (#35's switch), F2 (maintenance assets), F4 (the symbol), fixed
        assert fixed not in t, f"the statement still lists a fixed problem: {fixed}"
    audit = (ROOT / "docs/compliance/ACCESSIBILITY_AUDIT.md").read_text()
    for _, _, sc in legal.A11Y_KNOWN:
        assert sc.split(" ")[0] in audit, f"{sc}: the statement's known problems come from the audit"


def test_the_refunds_page_sells_nothing():
    c, _ = live()
    t = text(c.get("/refunds").text)
    assert "Nothing is for sale here, so there is nothing to refund" in t and "We take no payments" in t
    for path in LEGAL:
        t = text(c.get(path).text)
        assert not re.search(r"[£$€]\s?\d|\bper (month|year)\b|\bsubscription\b|\bfree trial\b|\bbilling\b", t, re.I), path


def test_no_legal_page_claims_what_the_product_cannot_back_up():
    c, _ = live()
    t = " ".join(text(c.get(p).text) for p in (*LEGAL, "/pilot"))
    for never in (r"(?<!not )production-ready", r"trusted by", r"testimonial", r"ISO ?27001", r"SOC ?2", r"GDPR[- ]compliant", r"fully compliant", r"Cyber Essentials",
                  r"\bcertified\b", r"\baccredited\b", r"\bcustomers?\b", r"\d+ (firms|practices) (use|trust)", r"bank-grade", r"military-grade", r"guarantee",
                  r"\bEU[- ]only\b", r"\bUK[- ]only\b", r"(?<!never )\bsends? (an )?emails?\b"):
        assert not re.search(never, t, re.I), never
    terms = text(c.get("/terms").text)
    for must in ("fixed, fictional dataset", "not deployed to any firm", "no firm is using it", "not production-ready", "The system never sends email",
                 "nothing you do is saved or sent"):
        assert must in terms, must


def test_a_rename_reaches_the_legal_pages_and_the_footer(monkeypatch):
    """What this compliance pass renders (each legal page's main content and the footer's business line) follows product.NAME. The shared
    layout around it follows once the product-name change (src/product.py, tests/test_product_name.py) reaches this branch."""
    monkeypatch.setattr(product, "NAME", "Ledgerline")
    c, _ = live()
    for path in (*LEGAL, "/pilot"):
        page = c.get(path).text
        own = page[page.index("<main"):page.index("</main>")] + re.search(r'<p class="foot-business">.*?</p>', page).group(0)
        assert "Ledgerline" in own and "Docs" + "Due" not in own, path


def test_these_files_never_type_the_product_name():
    for rel in ("src/public/business.py", "src/public/legal.py", "tests/test_public_legal.py"):
        assert "Docs" + "Due" not in (ROOT / rel).read_text(), f"{rel}: use product.NAME"


@pytest.mark.parametrize("operator, contact", [(None, "x@example.test"), ("Op", None)])
def test_a_missing_operator_or_contact_is_said_plainly_and_the_form_stays_closed(operator, contact):
    s = Settings(database_url="postgresql://fake.invalid/db", operator_name=operator, contact_email=contact, form_secret=b"k" * 32)
    c = TestClient(P.create_public_app(s, store=Store(), clock=Clock()), raise_server_exceptions=False)
    t = text(c.get("/privacy").text)
    assert "not yet published" in t and "<form" not in c.get("/pilot").text
    assert legal.privacy("<b>Op</b>", "a@b.example.test").count("&lt;b&gt;Op&lt;/b&gt;") == 1, "the operator's name is escaped"
