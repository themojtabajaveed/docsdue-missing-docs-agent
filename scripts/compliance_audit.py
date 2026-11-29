"""Compliance pass evidence (session D): the planted-defect negative check for the legal pages, the business details and the pilot form's
consent, and a verify step for the compliance deliverables.

  negative-check  plant defects one at a time in a copy of the tree; each must make a named test fail (with an unmutated control first)
  verify          the deliverables exist, and the evidence says what the compliance PRs claim

Evidence goes to artifacts/compliance/. Nothing here contacts any service, and nothing is deployed. The business details are read from
src/public/business.py and the display name is built at run time: tests/test_public_legal.py and tests/test_product_name.py fail if either is
typed outside its one constant."""
import argparse, concurrent.futures as cf, json, os, pathlib, shutil, subprocess, sys, tempfile
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "compliance"
from public import business                                            # noqa: E402
NAME_LITERAL = "Docs" + "Due"                                          # built, never typed
MIN_MUTATIONS = 20
JUNIT = {"legal_junit.xml": 58, "legal_ui_junit.xml": 3}              # make test-compliance, make test-compliance-ui


def write(name, data):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(data if isinstance(data, str) else json.dumps(data, indent=1, sort_keys=True, default=str) + "\n")


def copy_tree() -> pathlib.Path:
    """The code, the tests and the deploy files the tests read, in a throwaway git repository (the tests list tracked files)."""
    d = pathlib.Path(tempfile.mkdtemp(prefix="compliance-neg-"))
    for p in ("src", "tests", "db", "docs/compliance", "render.yaml", ".env.example", ".gitignore"):
        s = ROOT / p
        (shutil.copytree(s, d / p, ignore=shutil.ignore_patterns("__pycache__")) if s.is_dir() else shutil.copy(s, d / p))
    subprocess.run(["git", "init", "-q"], cwd=d, check=True); subprocess.run(["git", "add", "-A"], cwd=d, check=True)
    return d


def run_mutation(m):
    import m2_audit as m2
    d = copy_tree()
    try:
        f = d / m["file"]; text = f.read_text()
        if m["old"] not in text: return dict(name=m["name"], applied=False, detected=False, note="mutation pattern not found: the negative check itself is stale", failing=[])
        f.write_text(text.replace(m["old"], m["new"], 1))
        rc, n, bad = m2._pytest(d, m["tests"], m["expect"])
        hit = [b for b in bad if any(e in b for e in m["expect"])]
        return dict(name=m["name"], file=m["file"], applied=True, detected=bool(hit) and rc != 0, tests_run=n, failing=sorted(bad)[:8], failing_total=len(bad))
    finally: shutil.rmtree(d, ignore_errors=True)


def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect)


BU, LE, PG, SE, AP = ("src/public/" + f for f in ("business.py", "legal.py", "pages.py", "settings.py", "app.py"))
TL, TS = "tests/test_public_legal.py", "tests/test_public_site.py"
MUT = [
    # ---- who runs the site, in one place
    M("footer: who runs the site is dropped", BU, "    return (f'<p class=\"foot-business\">{e(operated_by())} · {e(LOCATION)} · {mailto()}</p>'\n            f'<nav",
      "    return (f'<nav", [TL], ["names_who_runs_the_site"]),
    M("footer: the refunds page is not linked", BU, ', ("/refunds", "Refunds")', "", [TL], ["names_who_runs_the_site"]),
    M("footer: the demo screen loses the legal links", AP, "\n                        + '<span aria-hidden=\"true\"> · </span>' + business.legal_links()))", "))", [TL], ["names_who_runs_the_site"]),
    M("contact: the address is typed into the layout as well", PG, "{business.footer_html()}</div></footer>", "{business.footer_html()}<p>" + business.CONTACT_EMAIL + "</p></div></footer>",
      [TL], ["written_once"]),
    M("settings: the contact address comes from the environment again", SE, 'contact = (business.CONTACT_EMAIL or "").strip() or None',
      'contact = (env.get("DOCSDUE_CONTACT_EMAIL") or business.CONTACT_EMAIL or "").strip() or None', [TL], ["not_the_environment"]),
    M("settings: an unusable contact address is shown", SE, "    if contact and not EMAIL.fullmatch(contact): contact = None", "    pass", [TS], ["starts_only_in_public_demo"]),
    M("business: a postal address is made up", BU, "POSTAL_ADDRESS = None", 'POSTAL_ADDRESS = "1 Example Street"', [TL], ["no_business_detail_is_invented"]),
    M("terms: a company number is shown", LE, "<h2>Contact</h2>\n<p>{business.mailto()}</p>", "<h2>Contact</h2>\n<p>{business.mailto()}</p>\n<p>Company number 01234567.</p>",
      [TL], ["no_business_detail_is_invented"]),
    # ---- the privacy notice
    M("privacy: the form's lawful basis is legitimate interests again", LE, "<strong>Our lawful basis is your consent</strong>, which you give by ticking the box on the form.",
      "Our lawful basis is legitimate interests: replying to a request you chose to send.", [TL], ["article_13"]),
    M("privacy: the database's location is wrong", LE, "<strong>{e(db)}</strong>, in {e(db_where)}: stores", "<strong>{e(db)}</strong>, in the EU: stores",
      [TL], ["article_13"]),
    M("privacy: says the details stay EU-only", LE, "<li>Pilot requests are stored in {e(db_where)}.</li>", "<li>Pilot requests are stored in {e(db_where)}, and stay EU-only.</li>",
      [TL], ["article_13", "hosting_is_stated"]),
    M("privacy: the transfer to India is not disclosed", LE, "The UK has not recognised India as protecting personal data adequately.", "", [TL], ["article_13"]),
    M("privacy: complaints to us first are dropped", LE, "We will acknowledge your complaint within 30 days, and tell you what we are doing about it. ", "", [TL], ["article_13"]),
    M("privacy: the stored notice version is not the one shown", PG, "NOTICE_VERSION = business.LEGAL_VERSION", 'NOTICE_VERSION = "2026-10-14"', [TL], ["version_is_the_one_stored"]),
    # ---- the pilot form's consent
    M("consent: the tick box is ticked in advance", PG, 'type="checkbox" value="yes" required', 'type="checkbox" value="yes" checked required', [TL], ["asks_only_for"]),
    M("consent: the tick box no longer says why", BU, 'using my name, firm, work email and message only to reply to this pilot request. "', 'details. "', [TL], ["asks_only_for"]),
    M("form: a phone number is asked for", PG, '{field("firm", "Firm", maxlength=150, autocomplete="organization")}',
      '{field("firm", "Firm", maxlength=150, autocomplete="organization")}\n{field("phone", "Phone", kind="tel", maxlength=30, autocomplete="tel")}', [TL], ["asks_only_for"]),
    # ---- the other legal pages
    M("legal: the work-in-progress banner is dropped", LE, "    if business.LEGAL_REVIEWED: return version\n", "    return version\n", [TL], ["served_with_the_banner"]),
    M("legal: a page loads a stylesheet from another origin", LE, '<p class="lede">This site sets no cookies. The one thing it can store on your device',
      '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">\n<p class="lede">This site sets no cookies. The one thing it can store on your device',
      [TL], ["served_with_the_banner"]),
    M("cookies: the demo's shortcut setting in local storage is not disclosed", LE, " If you use it, your browser keeps your choice (on or off) in its local storage, "
      "under the name <code>mda.single-key-shortcuts</code>, so the demo remembers it next time. Nothing is stored until you use the switch.", "", [TL], ["no_banner"]),
    M("privacy: a retention period nothing enforces is promised again", LE,
      "There is no fixed period yet, and nothing deletes a request automatically: a request is deleted only when the operator deletes it by hand.",
      "Up to 12 months after you send it, and then it is deleted, together with our emails about it.", [TL], ["article_13"]),
    M("privacy: an email provider is guessed", BU, "EMAIL_PROVIDER = None ", 'EMAIL_PROVIDER = "Google (Gmail)" ', [TL], ["email_provider"]),
    M("settings: the pilot form is on unless switched off", SE, '(env.get("DOCSDUE_PILOT_FORM") or "").strip()', '(env.get("DOCSDUE_PILOT_FORM") or "on").strip()',
      [TS], ["starts_only_in_public_demo", "off_at_launch"]),
    M("cookies: the host's security-cookie caveat is dropped", LE, "(Cloudflare's is called <code>__cf_bm</code>)", "", [TL], ["no_banner"]),
    M("refunds: a price appears", LE, '<p class="lede">Nothing is for sale here, so there is nothing to refund.</p>',
      '<p class="lede">Nothing is for sale here, so there is nothing to refund.</p>\n<p>Plans start at £29 per month.</p>', [TL], ["sells_nothing"]),
    M("terms: claims production readiness", LE, "<li>It is not deployed to any firm, no firm is using it, and it is not production-ready.</li>",
      "<li>It is not deployed to any firm yet, but it is production-ready.</li>", [TL], ["cannot_back_up"]),
    M("accessibility: claims full conformance", LE, "The site does not meet all of it yet: the known problems are listed below.",
      "The site fully meets it.", [TL], ["what_still_fails"]),
    M("accessibility: a known problem is dropped", LE,
      '    ("The demo\'s lists", "Long client names are cut short with “…”, more so with larger letter and word spacing. The full name shows when you select the row.",\n'
      '     "1.4.12 Text Spacing (AA)"),\n', "",
      [TL], ["what_still_fails"]),
    M("terms: the product name is typed", LE, "def terms() -> str:\n    n = e(product.NAME)", 'def terms() -> str:\n    n = "' + NAME_LITERAL + '"', [TL],
      ["never_type_the_product_name", "rename"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("COMPLIANCE_NEG_WORKERS", "4"))) as ex: results = list(ex.map(run_mutation, MUT))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-compliance: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


def cmd_verify(a):
    problems = []
    for p in ("src/public/business.py", "src/public/legal.py", "tests/test_public_legal.py", "tests/test_public_legal_browser.py",
              *[f"artifacts/compliance/{n}" for n in (*JUNIT, "negative_check.json", "browser/axe_results.json")]):
        if not (ROOT / p).exists(): problems.append(f"missing deliverable: {p}")
    if problems: return finish(problems)
    nc = json.loads((EVID / "negative_check.json").read_text())
    if not nc["ok"] or nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]):
        problems.append("negative check incomplete or a planted defect went undetected")
    for fn, minimum in JUNIT.items():
        cases = list(ET.parse(EVID / fn).getroot().iter("testcase"))
        bad = [c.get("name") for c in cases if c.find("failure") is not None or c.find("error") is not None or c.find("skipped") is not None]
        if len(cases) < minimum: problems.append(f"{fn}: only {len(cases)} tests (expected at least {minimum})")
        if bad: problems.append(f"{fn}: failed, errored or skipped: {bad[:5]}")
    axe = json.loads((EVID / "browser" / "axe_results.json").read_text())
    if {x["width"] for x in axe} != {"phone", "desktop"} or any(x["violations"] for x in axe):
        problems.append("axe results are incomplete or record a WCAG violation on a legal page")
    rep = EVID / "a11y" / "report.json"                                    # make audit-a11y: the whole site, evidence for docs/compliance/ACCESSIBILITY_AUDIT.md
    if not rep.exists(): problems.append("missing deliverable: artifacts/compliance/a11y/report.json (make audit-a11y)")
    else:
        rows = json.loads(rep.read_text())["rows"]
        public = [r for r in rows if not r["page"].startswith("demo-") and r["page"] != "maintenance"]
        if len({r["page"] for r in rows}) < 17 or any(r["violations"] or r.get("focus_problems") or r.get("targets") or r["sideways"] for r in public):
            problems.append("the accessibility audit is incomplete or records a failure on a public page")
    notes = ROOT / "docs/milestones/LEGAL_RISK_NOTES.md"
    if not notes.exists(): print("  note: docs/milestones/LEGAL_RISK_NOTES.md is internal-only and not in this copy: its checks were skipped")
    else:
        t = notes.read_text()
        for must in ("not legal advice", "## 1. Business facts used, and the blanks to fill", "## 3. What specifically needs a solicitor", "## Sources", "blocked"):
            if must not in t: problems.append(f"LEGAL_RISK_NOTES.md lacks {must!r}")
    if business.POSTAL_ADDRESS is not None or business.VAT_NUMBER is not None or business.COMPANY_NUMBER is not None:
        problems.append("a business detail that the operator has not given is filled in")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-compliance:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]
    return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
