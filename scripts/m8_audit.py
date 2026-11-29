"""M8 evidence: the hand-off lifecycle over the staff API, the planted-defect negative check, and verify-m8.

  lifecycle       a VAT job from a precise checklist to an approved chase, handed off as a Gmail compose link, a mailto: link and plain text (each
                  decoded back to exactly the approved message), a system send refused because it was handed off, a staff send report, a reported
                  bounce that flags the job "not delivered" (nothing retried), four-eyes switched on (the author cannot approve; a colleague does),
                  the flag cleared by a new chase, and a stale approval refused. Real throwaway PostgreSQL 16; nothing is sent. Writes
                  lifecycle_transcript.txt.
  negative-check  plant defects one at a time in a copy of the tree; each must make a named test fail (with an unmutated control first)
  verify          check every deliverable and that the evidence says what M8 claims"""
import argparse, concurrent.futures as cf, json, os, pathlib, re, shutil, sys, tempfile
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "milestones" / "M8"
JUNIT = {"handoff_junit.xml": 50, "handoff_ui_junit.xml": 8}
MIN_MUTATIONS = 20
MIN_LIFECYCLE_STEPS = 25


def write(name, data):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(data if isinstance(data, str) else json.dumps(data, indent=1, sort_keys=True, default=str) + "\n")


def cmd_lifecycle(a):
    import intake_fixtures as X
    import mda_support as M
    from mdb import seed
    from test_checklist_db import publish
    from test_extraction_worker import approve as approve_config, policy
    from test_handoff_links import decode_gmail, decode_mailto
    out, failures, steps = [], [], [0]
    T = seed.tenant_id("alder"); CID = seed.client_id("alder", seed.CLIENTS[0][1]); EMAIL = "accounts@fenwick-bakery.example.test"
    tok = lambda who="reviewer", practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
    saved = os.environ.get("MDA_SEND_MODE")
    c = M.new_cluster(); work = pathlib.Path(tempfile.mkdtemp(prefix="m8-life-"))
    try:
        os.environ.pop("MDA_SEND_MODE", None)
        env = M.build_database(c, "handoff", work / "store")
        publish(env); policy(env, [approve_config(env)])
        api = env.client()

        def http(title, method, path, status, headers=None, show=None, **kw):
            r = getattr(api, method)(path, headers=headers if headers is not None else tok(), **kw); steps[0] += 1
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text
            shown = (show(body) if show and r.status_code < 300 else body) if isinstance(body, dict) else body[:600]
            out.append(f"\n> {method.upper()} {path}   # {title}\n< {r.status_code} {json.dumps(shown, default=str)[:1400] if isinstance(shown, (dict, list)) else shown}")
            if r.status_code != status: failures.append(f"{title}: HTTP {r.status_code}, expected {status}: {str(body)[:200]}")
            return body

        def expect(cond, what):
            out.append(f"  check: {what}: {'ok' if cond else 'FAILED'}")
            if not cond: failures.append(what)
        hs = lambda b: {"status": b["status"], "outcome": b["handoff"]["outcome"], "outcome_text": b["handoff"]["outcome_text"], "opened": b["handoff"]["opened"],
                        "options": {k: v["available"] for k, v in (b["handoff"]["options"] or {}).items()}, "stale_reasons": b["stale_reasons"]}
        bind = lambda d: {"message_sha256": d["message_sha256"], "checklist_version": d["checklist_version"]}
        out.append("# M8 lifecycle: an approved chase handed to the accountant, who sends it from their own mailbox. Real PostgreSQL 16; synthetic data.\n"
                   "# The system sends nothing and contacts no mail service: the links are only built and decoded here, never opened.")
        http("the client's contact address", "patch", f"/v1/tenants/{T}/clients/{CID}", 200, json={"contact_email": EMAIL})
        job = http("a VAT job for Q1 2026", "post", f"/v1/tenants/{T}/jobs", 201, json={"client_id": str(CID), "title": "VAT Q1 2026", "period_start": "2026-01-01", "period_end": "2026-03-31", "status": "open"})
        J = lambda t="": f"/v1/tenants/{T}/jobs/{job['id']}" + t; D = lambda did, t="": f"/v1/tenants/{T}/drafts/{did}" + t
        vat = next(t["id"] for t in http("templates", "get", f"/v1/tenants/{T}/requirement-templates", 200, show=lambda b: len(b["items"]))["items"] if t["builtin"] and t["key"] == "vat_quarterly")
        ck = http("pin the VAT template", "put", J("/checklist"), 200, json={"template_id": vat}, show=lambda b: b["summary"])
        for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
            ck = http(f"answer {k}", "post", J("/requirements/facts"), 200, json={"key": k, "value": v, "checklist_version": ck["checklist_version"]}, show=lambda b: b["summary"])
        pol = http("the approval policy (R44): default", "get", f"/v1/tenants/{T}/approval-policy", 200)
        expect(pol["four_eyes"] is False, "four-eyes is off by default: a single approver")
        d1 = http("a draft from the checklist", "post", J("/drafts"), 201, json={"checklist_version": ck["checklist_version"]}, show=hs)
        http("the author approves it (single approver)", "post", D(d1["id"], "/approvals"), 201, json=bind(d1), show=hs)
        st = http("the approved draft offers three hand-offs", "get", D(d1["id"]), 200, show=hs)
        expect(all(v["available"] for v in st["handoff"]["options"].values()), "Gmail, mail app and copy are all available")
        g = http("Open in Gmail", "post", D(d1["id"], "/handoffs"), 201, json={"kind": "gmail"}, show=lambda b: {k: b[k] for k in ("kind", "url", "opened_count", "sent_by_system", "note")})
        expect(decode_gmail(g["url"]) == (EMAIL, d1["subject"], d1["body"]), "the Gmail link decodes to exactly the approved recipient, subject and body")
        m = http("Open in mail app", "post", D(d1["id"], "/handoffs"), 201, json={"kind": "mailto"}, show=lambda b: {k: b.get(k) for k in ("kind", "url", "opened_count", "warning")})
        expect(decode_mailto(m["url"]) == (EMAIL, d1["subject"], d1["body"]) and m["warning"] == "You opened this 2 times. Send it only once.", "the mailto: link too, and a second opening warns")
        t = http("Copy text", "post", D(d1["id"], "/handoffs"), 201, json={"kind": "text"}, show=lambda b: {"kind": b["kind"], "text_starts": b["text"][:60], "footer": next((l for l in b["text"].splitlines() if "NOT SENT" in l), None)})
        expect("NOT SENT" in t["text"], "the copied text says it was not sent by the system")
        os.environ["MDA_SEND_MODE"] = "fake"
        r = http("the test transport refuses a handed-off approval (one message per approval)", "post", D(d1["id"], "/send-intents"), 409, json=bind(d1))
        expect(r.get("error") == "handed_off", "a hand-off and a system send exclude each other")
        os.environ.pop("MDA_SEND_MODE", None)
        http("the reviewer says it was sent unchanged", "post", D(d1["id"], "/send-report"), 201, json={"kind": "sent_unchanged"}, show=hs)
        http("a bounce needs a note", "post", D(d1["id"], "/send-report"), 422, json={"kind": "not_delivered"})
        st = http("the reviewer reports a bounce (R47)", "post", D(d1["id"], "/send-report"), 201, json={"kind": "not_delivered", "note": "mailer-daemon: address not found"}, show=hs)
        expect(st["handoff"]["outcome"] == "not_delivered" and st["handoff"]["outcome_text"].startswith("Failed: not delivered"), "the chase is failed: not delivered")
        j = http("the job is flagged", "get", J(), 200, show=lambda b: b["delivery"])
        expect(j["delivery"]["not_delivered"] and "Not retried" in j["delivery"]["text"], "the job shows a clear 'not delivered' flag")
        b = http("the board's 'not delivered' filter", "get", f"/v1/tenants/{T}/board", 200, params={"view": "not_delivered"}, show=lambda b: [(x["title"], x["delivery"]["not_delivered"]) for x in b["items"]])
        expect([x["id"] for x in b["items"]] == [job["id"]], "the job is on the 'not delivered' board")
        expect(http("nothing was queued or retried", "get", J("/send-intents"), 200)["items"] == [], "no automatic retry")
        http("an admin switches four-eyes on (R44)", "put", f"/v1/tenants/{T}/approval-policy", 200, tok("admin"), json={"four_eyes": True, "reason": "two people approve every chase", "version": 0})
        http("a reviewer cannot change it", "put", f"/v1/tenants/{T}/approval-policy", 403, json={"four_eyes": False, "reason": "try", "version": 1})
        d2 = http("a new draft after the bounce", "post", J("/drafts"), 201, json={"checklist_version": ck["checklist_version"]}, show=hs)
        r = http("its author cannot approve it", "post", D(d2["id"], "/approvals"), 403, json=bind(d2))
        expect(r.get("error") == "four_eyes_required", "four-eyes: the author of a version cannot approve it")
        http("a colleague (the admin) approves it", "post", D(d2["id"], "/approvals"), 201, tok("admin"), json=bind(d2), show=hs)
        st = http("the author sees the colleague's approval as valid", "get", D(d2["id"]), 200, show=hs)
        expect(st["status"] == "approved", "a reviewer sees a colleague's approval as valid (the M6 defect fixed in 0011)")
        http("the author hands it off", "post", D(d2["id"], "/handoffs"), 201, json={"kind": "gmail"}, show=lambda b: {"kind": b["kind"], "opened_count": b["opened_count"]})
        j = http("the flag clears once a new chase goes out", "get", J(), 200, show=lambda b: b["delivery"])
        expect(j["delivery"]["not_delivered"] is False, "the 'not delivered' flag clears only when a new chase is handed off")
        http("a document arrives", "post", J("/uploads"), 202, params={"filename": "statement-feb.pdf"}, content=X.text_pdf([["NORTHGATE BANK PLC", "Statement"]]), show=lambda b: b["state"])
        r = http("a stale approval gets no link", "post", D(d2["id"], "/handoffs"), 409, json={"kind": "gmail"})
        expect("the_checklist_changed_since_approval" in r.get("reasons", []), "no link once the approval is stale")
        http("another practice cannot hand it off", "post", D(d2["id"], "/handoffs"), 404, tok("admin", "brindle"), json={"kind": "gmail"})
        tl = http("the job's timeline", "get", J("/timeline"), 200, show=lambda b: [e["by"] + ": " + e["text"] for e in b["items"]][-12:])
        expect(any("opened in Gmail for sending from a person's own mailbox (not sent by the system)" in e["text"] for e in tl["items"]), "the timeline records hand-offs, not sends")
        paths = sorted({getattr(x, "path", "") for x in env.app().routes})
        out.append(f"\n# routes containing 'send': {[p for p in paths if 'send' in p.lower()]}")
        key = os.environ.get("GEMINI_API_KEY", "")
        found = int(bool(key) and key in "\n".join(out)); out.append(f"\n# key values found in it: {found}")
        if found: failures.append("a key value appeared in the transcript")
    finally:
        if saved is None: os.environ.pop("MDA_SEND_MODE", None)
        else: os.environ["MDA_SEND_MODE"] = saved
        try: env.close()
        except Exception: pass
        c.destroy(); shutil.rmtree(work, ignore_errors=True)
    write("lifecycle_transcript.txt", "\n".join(out) + f"\n\n# steps: {steps[0]}; failures: {len(failures)}\n" + "".join(f"#   - {f}\n" for f in failures))
    write("lifecycle.json", {"ok": not failures, "steps": steps[0], "problems": failures})
    print(f"lifecycle: {'PASS' if not failures else 'FAIL'} ({steps[0]} steps)"); [print("  -", f) for f in failures]
    return 1 if failures else 0


def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect)


def ML(name, file, pairs, tests, expect): return dict(name=name, file=file, old=[a for a, _ in pairs], new=[b for _, b in pairs], tests=tests, expect=expect)


HO, CO, AP, MG, JS = "src/drafts/handoff.py", "src/drafts/compose.py", "src/api/app.py", "db/migrations/0011_handoffs.up.sql", "src/api/static/staff/app.js"
TL, TA, TD, TU = ("tests/test_" + f + ".py" for f in ("handoff_links", "handoff_api", "handoff_db", "handoff_ui_browser"))
MUT = [
    # ---- the links
    M("links: the subject is not encoded", HO, "&su={_q(subject)}", "&su={subject}", [TL], ["decode_to_exactly", "adds_a_parameter"]),
    M("links: mailto line breaks are not CRLF", HO, "_q(body.replace(chr(10), chr(13) + chr(10)))", "_q(body)", [TL], ["decode_to_exactly", "adds_a_parameter"]),
    M("links: the recipient is not checked", HO, "if not isinstance(to, str) or len(to) > 254 or not _ADDRESS.fullmatch(to): raise", "if False: raise", [TL], ["only_one_plain_address"]),
    M("links: the recipient check matches a part, not the whole", HO, "_ADDRESS.fullmatch(to)", "_ADDRESS.search(to)", [TL], ["only_one_plain_address"]),
    M("links: no length limit", HO, "if len(url) > GMAIL_MAX: raise", "if False: raise", [TL, TA], ["fall_back_to_copy", "long_message"]),
    M("links: a cc parameter rides along", HO, 'url = f"{GMAIL_BASE}?view=cm&fs=1&to={_q(to)}&su={_q(subject)}&body={_q(body)}"', 'url = f"{GMAIL_BASE}?view=cm&fs=1&to={_q(to)}&su={_q(subject)}&body={_q(body)}&cc="', [TL], ["decode_to_exactly", "no_cc_bcc"]),
    # ---- the API
    M("api: a stale approval is handed off", AP, 'if st["status"] != "approved":\n                raise HTTPException(409, detail={"error": "not_handoffable"', 'if st["status"] not in ("approved", "approval_stale"):\n                raise HTTPException(409, detail={"error": "not_handoffable"', [TA], ["still_valid"]),
    M("api: buttons are offered on a stale approval", AP, 'if status == "approved" and not out["system_send"]:', 'if not out["system_send"]:', [TA, TU], ["still_valid", "stale_approval"]),
    M("api: a hand-off despite a system send", AP, 'if st["handoff"]["system_send"]: raise HTTPException(409, detail={"error": "already_sent_by_system", "message": "This approval was handed to the test transport. Handing it off too', 'if False: raise HTTPException(409, detail={"error": "already_sent_by_system", "message": "This approval was handed to the test transport. Handing it off too', [TA], ["exclude_each_other"]),
    M("api: a system send despite a hand-off", AP, 'if st["handoff"]["opened_count"]:\n                raise HTTPException(409, detail={"error": "handed_off"', 'if False:\n                raise HTTPException(409, detail={"error": "handed_off"', [TA], ["exclude_each_other"]),
    M("api: a correction without a note", AP, "if n == 1 and not body.note: raise", "if False: raise", [TA], ["corrected_at_most_once"]),
    M("api: four-eyes is not checked before the database", AP, 'if pol and pol[0] and str(d["created_by"]) == str(p.user_id):', "if False:", [TA], ["author_cannot_approve"]),
    M("api: a reported bounce does not flag the job", AP, '        if nd: return {"not_delivered": True', '        if False: return {"not_delivered": True', [TA, TU], ["reported_bounce", "flagged_on_the_board"]),
    M("api: the flag never clears", AP, "JOIN mda.chase_drafts d ON d.tenant_id = %s AND d.id = x.draft_id ORDER BY d.version DESC LIMIT 1", "JOIN mda.chase_drafts d ON d.tenant_id = %s AND d.id = x.draft_id ORDER BY d.version ASC LIMIT 1", [TA], ["reported_bounce"]),
    M("api: a test-transport bounce does not flag the job", AP, "AND decision_id = %s AND state = 'bounced'", "AND decision_id = %s AND state = 'nope'", [TA], ["bounce_on_the_test_transport"]),
    M("api: a reviewer sees a colleague's approval as stale again", AP, 'cur.execute("SELECT mda.member_role(%s, %s)", (str(tid), str(dec["created_by"])))', 'cur.execute("SELECT role FROM mda.memberships WHERE tenant_id = %s AND user_id = %s AND revoked_at IS NULL", (str(tid), str(dec["created_by"])))', [TD, TA], ["colleagues_approval", "author_cannot_approve"]),
    # ---- staleness
    M("staleness: switching four-eyes on leaves an author's approval valid", CO, '        out.append("four_eyes_now_required")', "        pass", [TA], ["stale_for_good"]),
    # ---- the database
    M("db: a hand-off of another message", MG, "     OR k.message_sha256 IS DISTINCT FROM NEW.message_sha256 OR d.message_sha256 IS DISTINCT FROM NEW.message_sha256\n", "\n", [TD], ["binds_exactly"]),
    M("db: a system send after a hand-off", MG, "  IF EXISTS (SELECT 1 FROM mda.draft_handoffs h WHERE h.tenant_id = NEW.tenant_id AND h.decision_id = NEW.decision_id) THEN", "  IF false THEN", [TD], ["exclude_each_other_in_the_database"]),
    M("db: a report without a hand-off", MG, "  IF NOT EXISTS (SELECT 1 FROM mda.draft_handoffs h WHERE h.tenant_id = NEW.tenant_id AND h.decision_id = NEW.decision_id) THEN\n    RAISE EXCEPTION 'a send can be reported", "  IF false THEN\n    RAISE EXCEPTION 'a send can be reported", [TD], ["needs_a_hand_off"]),
    ML("db: a correction without a note (the trigger and the table check: two layers)", MG, [("IF NEW.seq = 2 AND NEW.note IS NULL THEN RAISE", "IF false THEN RAISE"),
       ("  CHECK (seq = 1 OR note IS NOT NULL)                                  -- a correction says why\n", "  CHECK (true)\n")], [TD], ["needs_a_hand_off"]),
    M("db: a report corrected again and again", MG, "IF n >= 2 THEN RAISE EXCEPTION 'a send report can be corrected once'", "IF false THEN RAISE EXCEPTION 'a send report can be corrected once'", [TD], ["needs_a_hand_off"]),
    M("db: four-eyes is not enforced", MG, "    IF author = NEW.created_by THEN RAISE EXCEPTION 'four-eyes approval", "    IF false THEN RAISE EXCEPTION 'four-eyes approval", [TD], ["enforced_by_the_database"]),
    M("db: switching four-eyes off revives old approvals", MG, "NEW.last_enabled_at := CASE WHEN NEW.four_eyes AND NOT OLD.four_eyes THEN clock_timestamp() ELSE OLD.last_enabled_at END;",
      "NEW.last_enabled_at := CASE WHEN NEW.four_eyes AND NOT OLD.four_eyes THEN clock_timestamp() WHEN NEW.four_eyes THEN OLD.last_enabled_at END;", [TA], ["stale_for_good"]),
    M("db: a colleague's role is readable from another practice", MG, "  WHERE p_tenant = mda.current_tenant_id() AND mda.actor_role(p_tenant) IS NOT NULL\n    AND m.tenant_id = p_tenant", "  WHERE m.tenant_id = p_tenant", [TD], ["only_inside"]),
    # ---- the screen
    M("ui: the Gmail tab can reach back to the screen", JS, 'rel: "noopener noreferrer", class: "go"', 'rel: "opener", class: "go"', [TU], ["says_it_was_sent"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    import m4_audit as m4
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M8_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M8_NEG_WORKERS", "3"))) as ex: results = list(ex.map(m4._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m8: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("db/migrations/0011_handoffs.up.sql", "db/migrations/0011_handoffs.down.sql", "src/drafts/handoff.py", "docs/milestones/M8.md", "docs/milestones/M8_PLAN.md",
              *[f"artifacts/milestones/M8/{n}" for n in (*JUNIT, "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt", "browser/axe_results.json")]): need(p)
    if problems: return finish(problems)
    for n in ("negative_check.json", "lifecycle.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    nc = json.loads((EVID / "negative_check.json").read_text())
    if nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]): problems.append("negative check incomplete or a defect went undetected")
    lc = json.loads((EVID / "lifecycle.json").read_text())
    if lc.get("steps", 0) < MIN_LIFECYCLE_STEPS: problems.append(f"lifecycle ran {lc.get('steps')} steps (expected at least {MIN_LIFECYCLE_STEPS})")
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
    if {x["width"] for x in axe} != {"phone", "desktop"} or any(v["impact"] in ("serious", "critical") for x in axe for v in x["violations"]): problems.append("axe results are incomplete or show a serious/critical violation")
    if len(list((EVID / "browser" / "screenshots").glob("*.png"))) < 10: problems.append("fewer than 10 screenshots")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("decodes to exactly the approved recipient", "handed_off", "four_eyes_required", "Failed: not delivered", "Not retried", "NOT SENT", "the_checklist_changed_since_approval",
                 "key values found in it: 0", "The system sends nothing"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_handoff_\w+\.py::(\w+)", status))
    if len(cited) < 10: problems.append(f"docs/STATUS.md cites {len(cited)} M8 test ids (expected at least 10)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m8 = (ROOT / "docs/milestones/M8.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps", "## Verified", "## Human acceptance still to do"):
        if h not in m8: problems.append(f"docs/milestones/M8.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,10})", m8)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if "ADR-014" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-014 is missing from docs/DECISIONS.md")
    risks = (ROOT / "docs/RISK_REGISTER.md").read_text()
    for r in ("R44", "R47"):
        row = next((l for l in risks.splitlines() if l.startswith(f"| {r} |")), "")
        if "M8" not in row or "build pending" in row: problems.append(f"docs/RISK_REGISTER.md: {r} is not updated for the M8 build")
    if "make verify-m8" not in (ROOT / "README.md").read_text(): problems.append("README.md does not document make verify-m8")
    for p in EVID.rglob("*"):
        if p.is_file() and p.suffix != ".png" and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|Bearer ey|token=ey", p.read_text(errors="ignore")):
            problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m8:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
