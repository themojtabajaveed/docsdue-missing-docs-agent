"""M6 evidence: the draft-and-approval lifecycle over the staff API, the local demo's self-check, the planted-defect negative check, and verify-m6.

  lifecycle       a VAT job from a precise checklist to a draft, an edit, an approval that goes stale when a document arrives, a fresh draft, an
                  approval and an export, on a real throwaway PostgreSQL 16 (FakeScanner, loopback fake provider). Writes lifecycle_transcript.txt.
  demo-check      runs `python scripts/demo.py --check` (the local end-to-end demo builds, serves the screen and answers)
  negative-check  plant defects one at a time in a copy of the tree; each must make a named test fail (with an unmutated control first)
  verify          check every deliverable and that the evidence says what M6 claims"""
import argparse, concurrent.futures as cf, json, os, pathlib, re, shutil, subprocess, sys, tempfile
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "milestones" / "M6"
JUNIT = {"approval_junit.xml": 22, "ui_junit.xml": 8}
MIN_MUTATIONS = 20
MIN_LIFECYCLE_STEPS = 20


def write(name, data):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(data if isinstance(data, str) else json.dumps(data, indent=1, sort_keys=True, default=str) + "\n")


def cmd_lifecycle(a):
    import intake_fixtures as X
    import mda_support as M
    from fake_provider import FakeProvider
    from mdb import seed
    from test_checklist_db import publish
    from test_extraction_worker import approve as approve_config, policy
    out, failures, steps = [], [], [0]
    T = seed.tenant_id("alder"); CID = seed.client_id("alder", seed.CLIENTS[0][1])
    tok = lambda who="reviewer", practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
    c = M.new_cluster(); work = pathlib.Path(tempfile.mkdtemp(prefix="m6-life-"))
    try:
        env = M.build_database(c, "drafts", work / "store")
        publish(env); policy(env, [approve_config(env)])
        api = env.client()

        def http(title, method, path, status, headers=None, show=None, **kw):
            r = getattr(api, method)(path, headers=headers if headers is not None else tok(), **kw); steps[0] += 1
            ct = r.headers.get("content-type", "")
            body = r.json() if ct.startswith("application/json") else r.text
            shown = (show(body) if show and r.status_code < 300 else body) if isinstance(body, dict) else body[:900]
            out.append(f"\n> {method.upper()} {path}   # {title}\n< {r.status_code} {json.dumps(shown, default=str)[:1500] if isinstance(shown, (dict, list)) else shown}")
            if r.status_code != status: failures.append(f"{title}: HTTP {r.status_code}, expected {status}: {str(body)[:200]}")
            return body

        def expect(cond, what):
            out.append(f"  check: {what}: {'ok' if cond else 'FAILED'}")
            if not cond: failures.append(what)
        dsum = lambda d: {"version": d["version"], "status": d["status"], "recipient": d["recipient"], "message_sha256": d["message_sha256"][:16],
                          "checklist_version": d["checklist_version"][:16], "stale_reasons": d["stale_reasons"], "items": [i["key"] for i in d["items"]], "sent": d["sent"]}
        out.append("# M6 lifecycle: from a precise checklist to an approved, exported chase. Real PostgreSQL 16 and workers; FakeScanner and the loopback\n"
                   "# FAKE provider (no model). Review-only: nothing in this system sends a message.")
        http("the client's contact address", "patch", f"/v1/tenants/{T}/clients/{CID}", 200, json={"contact_email": "accounts@fenwick-bakery.example.test"})
        http("the trading name documents use", "post", f"/v1/tenants/{T}/clients/{CID}/aliases", 201, tok("admin"), json={"alias": "Fenwick Bakery Ltd"})
        job = http("a VAT job for Q1 2026", "post", f"/v1/tenants/{T}/jobs", 201, json={"client_id": str(CID), "title": "VAT Q1 2026", "period_start": "2026-01-01", "period_end": "2026-03-31", "status": "open"})
        J = lambda t="": f"/v1/tenants/{T}/jobs/{job['id']}" + t; D = lambda did, t="": f"/v1/tenants/{T}/drafts/{did}" + t
        vat = next(t["id"] for t in http("templates", "get", f"/v1/tenants/{T}/requirement-templates", 200, show=lambda b: len(b["items"]))["items"] if t["builtin"] and t["key"] == "vat_quarterly")
        ck = http("pin the VAT template", "put", J("/checklist"), 200, json={"template_id": vat}, show=lambda b: b["summary"])
        for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
            ck = http(f"answer {k}", "post", J("/requirements/facts"), 200, json={"key": k, "value": v, "checklist_version": ck["checklist_version"]}, show=lambda b: b["summary"])
        stmt = lambda a_, b_: ["NORTHGATE BANK PLC", f"Statement date: {b_}", "Billed to: Fenwick Bakery Ltd", f"Statement period: {a_} to {b_}", "Balance: £1,000.00"]
        for name, lines in (("statement-jan.pdf", stmt("1 January 2026", "31 January 2026")), ("statement-mar.pdf", stmt("1 March 2026", "31 March 2026")),
                            ("invoice-feb.pdf", ["ACME SUPPLIES LTD", "Invoice date: 14 February 2026", "Billed to: Fenwick Bakery Ltd", "Total due: £120.00"])):
            http(f"upload {name}", "post", J("/uploads"), 202, params={"filename": name}, content=X.text_pdf([lines]), show=lambda b: b["state"])
        with FakeProvider() as fake:
            env.drain(); env.drain_extraction(fake.url); steps[0] += 1; out.append("\n# intake and extraction workers ran (FakeScanner, FAKE provider)")
            ck = http("the checklist", "get", J("/requirements"), 200, show=lambda b: {i["key"]: i["state"] for i in b["items"]})
            inv = next(cd for i in ck["items"] if i["key"] == "purchase_invoices" for cd in i["candidates"])
            ck = http("accept the February invoice", "post", J("/requirements/links"), 200, json={"item_key": "purchase_invoices", "upload_id": inv["document"], "action": "accept",
                      "reason": "checked supplier, date and total", "checklist_version": ck["checklist_version"]}, show=lambda b: b["summary"])
            ck = http("confirm the purchase set", "post", J("/requirements/decisions"), 200, json={"item_key": "purchase_invoices", "action": "confirm_set_complete",
                      "reason": "client confirmed one purchase", "checklist_version": ck["checklist_version"]}, show=lambda b: b["summary"])
            http("a draft needs the current checklist version", "post", J("/drafts"), 409, json={"checklist_version": "0" * 64})
            d1 = http("make a draft from the checklist", "post", J("/drafts"), 201, json={"checklist_version": ck["checklist_version"]}, show=dsum)
            out.append("  draft text:\n" + "\n".join("    | " + l for l in d1["body"].splitlines()))
            expect([i["key"] for i in d1["items"]] == [i["key"] for i in ck["items"] if i["state"] == "missing"], "the draft asks for exactly the missing items")
            expect("1 February 2026 to 28 February 2026" in d1["body"] and "purchase" not in d1["body"].lower(), "it names the missing days and not what is complete")
            d2 = http("edit: a new immutable version", "post", D(d1["id"], "/versions"), 201, json={"version": 1, "subject": d1["subject"], "body": d1["body"] + "\nMany thanks."}, show=dsum)
            http("version 1 can no longer be approved", "post", D(d1["id"], "/approvals"), 409, json={"message_sha256": d1["message_sha256"], "checklist_version": d1["checklist_version"]})
            http("approving a message other than the one read is refused", "post", D(d2["id"], "/approvals"), 409, json={"message_sha256": "e" * 64, "checklist_version": d2["checklist_version"]})
            http("a read-only member cannot approve", "post", D(d2["id"], "/approvals"), 403, tok("readonly"), json={"message_sha256": d2["message_sha256"], "checklist_version": d2["checklist_version"]})
            http("an admin without MFA cannot approve", "post", D(d2["id"], "/approvals"), 403, tok("admin", mfa=False), json={"message_sha256": d2["message_sha256"], "checklist_version": d2["checklist_version"]})
            a2 = http("the reviewer approves this exact message", "post", D(d2["id"], "/approvals"), 201, json={"message_sha256": d2["message_sha256"], "checklist_version": d2["checklist_version"]}, show=dsum)
            http("a second approval of the same version is a conflict", "post", D(d2["id"], "/approvals"), 409, tok("admin"), json={"message_sha256": d2["message_sha256"], "checklist_version": d2["checklist_version"]})
            http("a document arrives after approval", "post", J("/uploads"), 202, params={"filename": "statement-feb.pdf"}, content=X.text_pdf([stmt("1 February 2026", "28 February 2026")]), show=lambda b: b["state"])
            st = http("the approval is now stale", "get", D(d2["id"]), 200, show=dsum)
            expect(st["status"] == "approval_stale" and "the_checklist_changed_since_approval" in st["stale_reasons"], "a document arrival invalidates the approval (invariant 3)")
            http("and cannot be exported", "get", D(d2["id"], "/export"), 409)
            env.drain(); env.drain_extraction(fake.url); steps[0] += 1; out.append("\n# workers ran again")
        ck = http("the checklist after the February statement (a person accepts it)", "get", J("/requirements"), 200, show=lambda b: {i["key"]: i["state"] for i in b["items"]})
        for i in ck["items"]:
            for cd in i["candidates"]:
                if i["key"].startswith("bank_statements"):
                    ck = http(f"accept {cd['filename']}", "post", J("/requirements/links"), 200, json={"item_key": i["key"], "upload_id": cd["document"], "action": "accept", "reason": "dates checked", "checklist_version": ck["checklist_version"]}, show=lambda b: b["summary"])
        missing = [i["key"] for i in ck["items"] if i["state"] == "missing"]
        d3 = http("a fresh draft from the current checklist", "post", J("/drafts"), 201, json={"checklist_version": ck["checklist_version"]}, show=dsum)
        expect([i["key"] for i in d3["items"]] == missing and "bank statements" not in d3["body"].lower(), "the new draft no longer asks for statements that arrived")
        http("approve it", "post", D(d3["id"], "/approvals"), 201, json={"message_sha256": d3["message_sha256"], "checklist_version": d3["checklist_version"]}, show=dsum)
        txt = http("export for manual sending", "get", D(d3["id"], "/export"), 200)
        expect(txt.startswith("To: accounts@fenwick-bakery.example.test") and "NOT SENT" in txt and d3["message_sha256"] in txt, "the export is exactly the approved message and says it was not sent")
        http("another practice cannot see the draft", "get", D(d3["id"]), 404, tok("admin", "brindle"))
        tl = http("the job's timeline", "get", J("/timeline"), 200, show=lambda b: [e["kind"] + ": " + e["text"] for e in b["items"]][-8:])
        expect(any("not sent by the system" in e["text"] for e in tl["items"]), "the timeline records the export, not a send")
        board = http("the board, outstanding", "get", f"/v1/tenants/{T}/board", 200, params={"view": "all"}, show=lambda b: [(x["title"], x["checklist"] and x["checklist"]["summary"], x["latest_draft"]) for x in b["items"] if x["title"] == "VAT Q1 2026"])
        paths = sorted({getattr(r, "path", "") for r in env.app().routes})
        sends = [p for p in paths if "send" in p.lower()]
        expect(all("send-intents" in p or "send-allowlist" in p or p.endswith("/send-report") for p in sends), "no route sends anything here (M7's send-intent routes refuse while sending is off; M8's send-report only records what staff say)")
        out.append(f"\n# routes containing 'send': {[p for p in paths if 'send' in p.lower()]}")
        key = os.environ.get("GEMINI_API_KEY", "")
        found = int(bool(key) and key in "\n".join(out)); out.append(f"\n# key values found in it: {found}")
        if found: failures.append("a key value appeared in the transcript")
    finally:
        try: env.close()
        except Exception: pass
        c.destroy(); shutil.rmtree(work, ignore_errors=True)
    write("lifecycle_transcript.txt", "\n".join(out) + f"\n\n# steps: {steps[0]}; failures: {len(failures)}\n" + "".join(f"#   - {f}\n" for f in failures))
    write("lifecycle.json", {"ok": not failures, "steps": steps[0], "problems": failures})
    print(f"lifecycle: {'PASS' if not failures else 'FAIL'} ({steps[0]} steps)"); [print("  -", f) for f in failures]
    return 1 if failures else 0


def cmd_demo_check(a):
    """The demo self-check twice: as on Linux (network isolation required), and with the developer-machine switch MDA_DEMO_NO_NETNS=1 (macOS)."""
    parts, rcs = [], []
    for mode in ("", "1"):
        env = {k: v for k, v in os.environ.items() if k not in ("MDA_DEMO_NO_NETNS", "MDA_DEMO_CONTACT_EMAIL")}
        if mode: env["MDA_DEMO_NO_NETNS"] = mode
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo.py"), "--check", "--port", "8797"], capture_output=True, text=True, cwd=ROOT, timeout=900, env=env)
        text = "\n".join(l for l in (r.stdout + r.stderr).splitlines() if not l.startswith("applying ") and "Deprecation" not in l and "testclient" not in l)
        parts.append(f"$ {'MDA_DEMO_NO_NETNS=1 ' if mode else ''}python scripts/demo.py --check\n{text}\nexit status: {r.returncode}\n"); rcs.append(r.returncode)
    write("demo_check.txt", "\n".join(parts))
    print(f"demo check: {'PASS' if not any(rcs) else 'FAIL'} (isolation required: {rcs[0]}; MDA_DEMO_NO_NETNS=1: {rcs[1]})")
    return 1 if any(rcs) else 0


def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect)


def ML(name, file, pairs, tests, expect): return dict(name=name, file=file, old=[a for a, _ in pairs], new=[b for _, b in pairs], tests=tests, expect=expect)


CO, AP, MG, JS, SP = "src/drafts/compose.py", "src/api/app.py", "db/migrations/0009_drafts.up.sql", "src/api/static/staff/app.js", "src/api/staff_pages.py"
TA_, TD, TU = "tests/test_drafts_api.py", "tests/test_drafts_db.py", "tests/test_staff_ui_browser.py"
MUT = [
    M("compose: unclear items are chased too", CO, 'if i["state"] == "missing"]', 'if i["state"] in ("missing", "unclear")]', [TA_], ["exactly_the_missing", "never_reach_a_draft"]),
    M("compose: an item's explanation (with file names) reaches the draft", CO, '    lines += ["", FOOTER, "", "Thank you,", practice_name]',
      '    lines += [i["explanation"] for i in checklist["items"]]\n    lines += ["", FOOTER, "", "Thank you,", practice_name]', [TA_], ["never_reach_a_draft", "never_carry_document_text"]),
    M("staleness: a checklist change is ignored", CO, 'if decision["checklist_version"] != checklist_version: out.append("the_checklist_changed_since_approval")', "pass", [TA_, TU], ["arriving_after", "goes_stale"]),
    M("staleness: a contact change is ignored", CO, 'if contact_email is None or decision["recipient"] != contact_email: out.append("the_client_contact_address_changed")', "pass", [TA_], ["contact_change"]),
    M("staleness: a newer version is ignored", CO, 'if draft["version"] != latest_version: out.append("a_newer_draft_version_exists")', "pass", [TA_], ["edit_is_a_new_version"]),
    M("staleness: a revoked approver still counts", CO, 'if approver_role not in ("admin", "reviewer"): out.append("the_approver_is_no_longer_a_reviewer_or_admin")', "pass", [TA_], ["revoked_approver"]),
    M("api: approval ignores the message hash", AP, 'if body.message_sha256 != d["message_sha256"]:\n                raise HTTPException(409, detail={"error": "message_changed"', 'if False:\n                raise HTTPException(409, detail={"error": "message_changed"', [TA_], ["other_than_the_one_read"]),
    M("api: approval of a draft on an old checklist", AP, 'if current != d["checklist_version"] or body.checklist_version != current:', "if False:", [TA_], ["old_checklist"]),
    M("api: approval despite a changed contact", AP, '''            if cur.fetchone()[0] != d["recipient"]:
                raise HTTPException(409, detail={"error": "contact_changed"''', '''            if False:
                raise HTTPException(409, detail={"error": "contact_changed"''', [TA_], ["contact_change"]),
    M("api: a stale approval can be exported", AP, 'if st["status"] != "approved":\n                raise HTTPException(409, detail={"error": "not_exportable"', 'if st["status"] not in ("approved", "approval_stale"):\n                raise HTTPException(409, detail={"error": "not_exportable"', [TA_, TU], ["arriving_after", "contact_change", "edit_is_a_new_version", "goes_stale"]),
    M("api: drafting from an empty outstanding list", AP, 'except ValueError: raise HTTPException(409, detail={"error": "nothing_to_request"', 'except ValueError: msg = {"recipient": email, "subject": "x" * 5, "body": "y" * 20, "items": [{"key": "none"}]}\n            if False: raise HTTPException(409, detail={"error": "nothing_to_request"', [TA_], ["nothing_to_request"]),
    M("api: a draft without the current checklist version", AP, '''            locked_inputs(cur, tid, jid, body.checklist_version)
            ck = req_store.compute(cur, tid, jid, True)''', '''            ck = req_store.compute(cur, tid, jid, True)''', [TA_], ["current_checklist_version"]),
    M("api: the timeline answers for another practice's job", AP, '''            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", a)
            if cur.fetchone() is None: raise err(404, "not_found")
            ev = []''', "            ev = []", [TA_], ["roles_and_other"]),
    M("db: a draft can be rewritten after the fact", MG, "EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.%I FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change()', t || '_immutable', t);", "NULL;", [TD], ["nothing_is_rewritten", "one_per_version"]),
    M("db: two decisions on one version", MG, "  UNIQUE (tenant_id, draft_id),                                        -- one decision per draft version", "", [TD, TA_], ["one_per_version", "concurrent"]),
    M("db: a decision need not match the draft", MG, "IF NEW.message_sha256 <> d.message_sha256 OR NEW.recipient <> d.recipient OR NEW.checklist_version <> d.checklist_version THEN", "IF false THEN", [TD], ["binds_exactly"]),
    M("db: an edit may change the recipient", MG, "IF prev.recipient IS DISTINCT FROM NEW.recipient THEN RAISE EXCEPTION 'an edit cannot change the recipient'", "IF false THEN RAISE EXCEPTION 'an edit cannot change the recipient'", [TD], ["keep_the_recipient"]),
    M("db: the client may supply the message hash", MG, "  NEW.message_sha256 := encode(sha256(convert_to(NEW.recipient || E'\\n' || NEW.subject || E'\\n' || NEW.body, 'UTF8')), 'hex');", "", [TD], ["computes_the_message_hash", "binds_exactly"]),
    M("db: a rejected draft can be exported", MG, "IF k.action IS DISTINCT FROM 'approve' OR k.draft_id IS DISTINCT FROM NEW.draft_id", "IF k.draft_id IS DISTINCT FROM NEW.draft_id", [TD], ["only_an_approved"]),
    M("db: an older version can be decided", MG, "IF d.version <> latest THEN RAISE EXCEPTION 'only the latest draft version can be decided'", "IF false THEN RAISE EXCEPTION 'only the latest draft version can be decided'", [TD], ["older_version"]),
    M("ui: text is inserted as HTML", JS, 'else if (k === "text") e.textContent = v;', 'else if (k === "text") e.innerHTML = v;', [TU], ["document_text_is_text"]),
    M("ui: the CSP allows inline script", SP, "script-src 'self';", "script-src 'self' 'unsafe-inline';", [TU], ["document_text_is_text"]),
    M("ui: the token stays in the address bar", JS, '    history.replaceState(null, "", location.pathname + "#/board");\n    return true;', '    return true;', [TU], ["leaves_the_address_bar"]),
    ML("ui: the skip link breaks the screen", JS, [('if (location.hash && !location.hash.startsWith("#/")) return;', ""),
       ('document.querySelector(".skip").addEventListener("click", (ev) => { ev.preventDefault(); main().focus(); });', "")], [TU], ["reachable_by_keyboard"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M6_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    import m4_audit as m4
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M6_NEG_WORKERS", "3"))) as ex: results = list(ex.map(m4._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m6: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("db/migrations/0009_drafts.up.sql", "db/migrations/0009_drafts.down.sql", "src/drafts/compose.py", "src/api/staff_pages.py", "src/api/static/staff/index.html",
              "src/api/static/staff/app.js", "src/api/static/staff/app.css", "scripts/demo.py", "docs/milestones/M6.md", "docs/milestones/M6_PLAN.md",
              *[f"artifacts/milestones/M6/{n}" for n in (*JUNIT, "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt", "demo_check.txt", "browser/axe_results.json")]): need(p)
    if problems: return finish(problems)
    for n in ("negative_check.json", "lifecycle.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    nc = json.loads((EVID / "negative_check.json").read_text())
    if nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]): problems.append("negative check incomplete or a defect went undetected")
    lc = json.loads((EVID / "lifecycle.json").read_text())
    if lc.get("steps", 0) < MIN_LIFECYCLE_STEPS: problems.append(f"lifecycle ran {lc.get('steps')} steps (expected at least {MIN_LIFECYCLE_STEPS})")
    dc = (EVID / "demo_check.txt").read_text()
    if dc.count("exit status: 0") != 2 or "network isolation OFF (developer machine, MDA_DEMO_NO_NETNS=1)" not in dc: problems.append("the demo self-check did not pass in both modes")
    names = set()
    for fn, minimum in JUNIT.items():
        cases = list(ET.parse(EVID / fn).getroot().iter("testcase"))
        bad = [c for c in cases if c.find("failure") is not None or c.find("error") is not None]
        skipped = [c for c in cases if c.find("skipped") is not None]
        if len(cases) < minimum: problems.append(f"{fn}: only {len(cases)} tests (expected at least {minimum})")
        if bad: problems.append(f"{fn}: {len(bad)} failed/errored tests")
        if skipped: problems.append(f"{fn}: {len(skipped)} skipped tests (a skipped test is not evidence)")
        names |= {c.get("name", "").split("[")[0] for c in cases}
    axe = json.loads((EVID / "browser" / "axe_results.json").read_text())
    if {(x["width"]) for x in axe} != {"phone", "desktop"} or any(v["impact"] in ("serious", "critical") for x in axe for v in x["violations"]): problems.append("axe results are incomplete or show a serious/critical violation")
    shots = list((EVID / "browser" / "screenshots").glob("*.png"))
    if len(shots) < 8: problems.append(f"only {len(shots)} screenshots (expected 4 screens x 2 widths)")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("the_checklist_changed_since_approval", "NOT SENT", "not sent by the system", "message_changed", "already_decided", "key values found in it: 0", "FAKE provider", "1 February 2026 to 28 February 2026"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_(?:drafts_\w+|staff_ui_browser)\.py::(\w+)", status))
    if len(cited) < 8: problems.append(f"docs/STATUS.md cites {len(cited)} M6 test ids (expected at least 8)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m6 = (ROOT / "docs/milestones/M6.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps", "## Verified", "## Human acceptance still to do"):
        if h not in m6: problems.append(f"docs/milestones/M6.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,8})", m6)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if "ADR-012" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-012 is missing from docs/DECISIONS.md")
    risks = (ROOT / "docs/RISK_REGISTER.md").read_text()
    for r in ("R5", "R20"):
        row = next((l for l in risks.splitlines() if l.startswith(f"| {r} |")), "")
        if "M6" not in row: problems.append(f"docs/RISK_REGISTER.md: {r} is not updated for M6")
    readme = (ROOT / "README.md").read_text()
    for t in ("make verify-m6", "scripts/demo.py"):
        if t not in readme: problems.append(f"README.md does not document {t}")
    for p in EVID.rglob("*"):
        if p.is_file() and p.suffix != ".png" and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|Bearer ey|token=ey", p.read_text(errors="ignore")):
            problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m6:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "demo-check", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "demo-check": cmd_demo_check, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
