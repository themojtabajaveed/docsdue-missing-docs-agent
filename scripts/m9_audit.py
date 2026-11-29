"""M9 evidence: the review-queue lifecycle over the staff API, the planted-defect negative check, and verify-m9.

  lifecycle       one VAT job walked through every lane of the review queue with the two READ-ONLY views (GET /queue, GET /drafts/{id}/proof-chain)
                  read after each step: missing -> a document outside the period (wrong period) -> the finding confirmed -> a draft awaiting
                  approval -> approved (ready to send) -> opened in Gmail (waiting on the client; the proof chain says opening is not sending) ->
                  reported sent -> reported bounced (not delivered) -> a new chase. Every table's row count is compared before and after the
                  reads: the two views write nothing. Real throwaway PostgreSQL 16; synthetic data; nothing is sent. Writes lifecycle_transcript.txt.
  negative-check  plant defects one at a time in a copy of the tree; each must make a named test fail (with an unmutated control first)
  verify          check every deliverable and that the evidence says what M9 claims"""
import argparse, concurrent.futures as cf, json, os, pathlib, re, shutil, sys, tempfile
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "milestones" / "M9"
JUNIT = {"review_junit.xml": 40, "review_ui_junit.xml": 15}
MIN_MUTATIONS = 25
MIN_LIFECYCLE_STEPS = 25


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
    from test_review_queue import counts
    out, failures, steps = [], [], [0]
    T = seed.tenant_id("alder"); CID = seed.client_id("alder", seed.CLIENTS[0][1]); EMAIL = "accounts@fenwick-bakery.example.test"
    tok = lambda who="reviewer", practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
    c = M.new_cluster(); work = pathlib.Path(tempfile.mkdtemp(prefix="m9-life-"))
    env = None
    try:
        env = M.build_database(c, "review", work / "store")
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

        Q = f"/v1/tenants/{T}/queue"
        def lane(title, jid, who="reviewer"):
            before = counts(env)
            q = http(title, "get", Q, 200, tok(who), show=lambda b: {"counts": b["counts"], "row": next(({k: x[k] for k in ("lane", "group", "tone", "exception", "due_date", "owner")}
                                                                                                       for x in b["items"] if x["id"] == jid), None)})
            expect(counts(env) == before, "reading the queue wrote nothing (every table's row count unchanged)")
            return next(x for x in q["items"] if x["id"] == jid)

        def chain(title, did):
            before = counts(env)
            ch = http(title, "get", f"/v1/tenants/{T}/drafts/{did}/proof-chain", 200, show=lambda b: {"status": b["status"], "steps": [{k: v for k, v in s.items() if k in ("step", "done", "valid", "message_sha256", "count", "outcome", "by")} for s in b["steps"]], "note": b["note"]})
            expect(counts(env) == before, "reading the proof chain wrote nothing")
            return ch

        bind = lambda d: {"message_sha256": d["message_sha256"], "checklist_version": d["checklist_version"]}
        out.append("# M9 lifecycle: one VAT job through every lane of the review queue, read with the two read-only views after each step.\n"
                   "# Real PostgreSQL 16; synthetic data. The system sends nothing: 'opened in Gmail' only builds a link, and a report is a person's word.")
        http("the client's contact address", "patch", f"/v1/tenants/{T}/clients/{CID}", 200, json={"contact_email": EMAIL})
        http("the name the client trades under", "post", f"/v1/tenants/{T}/clients/{CID}/aliases", 201, tok("admin"), json={"alias": "Fenwick Bakery Ltd"})
        job = http("a VAT job for Q1 2026", "post", f"/v1/tenants/{T}/jobs", 201, json={"client_id": str(CID), "title": "VAT Q1 2026", "period_start": "2026-01-01", "period_end": "2026-03-31", "status": "open"})
        jid = job["id"]
        J = lambda t="": f"/v1/tenants/{T}/jobs/{jid}" + t; D = lambda did, t="": f"/v1/tenants/{T}/drafts/{did}" + t
        r = lane("before a checklist: a decision is needed", jid)
        expect((r["lane"], r["exception"]["code"]) == ("needs_decision", "no_checklist"), "a job with no checklist needs a decision")
        vat = next(t["id"] for t in http("templates", "get", f"/v1/tenants/{T}/requirement-templates", 200, show=lambda b: len(b["items"]))["items"] if t["builtin"] and t["key"] == "vat_quarterly")
        ck = http("pin the VAT template", "put", J("/checklist"), 200, json={"template_id": vat}, show=lambda b: b["summary"])
        r = lane("the template's questions are unanswered", jid)
        expect(r["exception"]["code"] == "question", "an unanswered checklist question is the exception shown")
        for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
            ck = http(f"answer {k}", "post", J("/requirements/facts"), 200, json={"key": k, "value": v, "checklist_version": ck["checklist_version"]}, show=lambda b: b["summary"])
        r = lane("nothing received yet", jid)
        expect((r["lane"], r["exception"]["code"], r["due_date"]) == ("needs_decision", "missing", "2026-05-07"), "missing documents; VAT due 7 May 2026 (derived: period end + 1 month + 7 days)")
        expect(r["owner"]["initials"] == "RA" and r["tone"] == "amber", "the owner is the reviewer who opened the job; amber means a decision is needed")
        lines = ["ACME SUPPLIES LTD", "Invoice date: 14 December 2025", "Billed to: Fenwick Bakery Ltd", "Total due: £80.00"]
        http("an invoice from the previous quarter arrives", "post", J("/uploads"), 202, params={"filename": "invoice-dec-2025.pdf"}, content=X.text_pdf([lines]), show=lambda b: b["state"])
        r = lane("while it is checked and read", jid)
        expect(r["group"] == "being_read" and r["lane"] is None, "a document being read waits outside the lanes")
        with FakeProvider() as fake:
            env.drain(); env.drain_extraction(fake.url)
        r = lane("read: dated outside the quarter", jid)
        expect((r["exception"]["code"], r["exception"]["chip"]) == ("wrong_period", "Wrong period") and r["exception"]["document"], "the finding: wrong period, with the document named")
        ck = http("the checklist as the reviewer sees it", "get", J("/requirements"), 200, show=lambda b: b["summary"])
        http("the reviewer confirms the finding (the document does not count), with a reason", "post", J("/requirements/links"), 200,
             json={"item_key": r["exception"]["item"], "upload_id": r["exception"]["document"], "action": "reject", "reason": "dated December 2025: the previous quarter", "checklist_version": ck["checklist_version"]},
             show=lambda b: b["summary"])
        r = lane("after the decision", jid)
        expect(r["exception"]["code"] == "missing", "the item is chased again")
        ck = http("the checklist the draft is built from", "get", J("/requirements"), 200, show=lambda b: b["checklist_version"])
        d1 = http("a draft from the checklist", "post", J("/drafts"), 201, json={"checklist_version": ck["checklist_version"]}, show=lambda b: {k: b[k] for k in ("version", "status", "subject", "message_sha256")})
        expect("December 2025" not in d1["body"] and "ACME" not in d1["body"], "the draft quotes no document text (built from checklist facts only)")
        r = lane("a draft waits for approval", jid)
        expect(r["exception"]["code"] == "awaiting_approval" and r["latest_draft"]["status"] == "awaiting_approval", "awaiting approval: still a decision")
        ch = chain("the proof chain before approval", d1["id"])
        expect([s["done"] for s in ch["steps"]] == [True, False, False, False] and ch["steps"][1]["message_sha256"] is None, "draft done; nothing approved, opened or reported")
        http("the reviewer approves this exact message", "post", D(d1["id"], "/approvals"), 201, json=bind(d1), show=lambda b: b["status"])
        r = lane("approved", jid)
        expect((r["lane"], r["exception"]["code"]) == ("ready_to_send", "ready_to_send") and r["tone"] != "green", "approved: ready to send (not green: nothing is complete)")
        ch = chain("the proof chain after approval", d1["id"])
        expect(ch["steps"][1]["done"] and ch["steps"][1]["valid"] and ch["steps"][1]["message_sha256"] == d1["message_sha256"], "approved: who, when and the full message fingerprint")
        http("Open in Gmail (a link is built; nothing is sent)", "post", D(d1["id"], "/handoffs"), 201, json={"kind": "gmail"}, show=lambda b: {k: b[k] for k in ("kind", "opened_count", "sent_by_system")})
        r = lane("opened in Gmail", jid)
        expect(r["lane"] == "waiting_on_client", "opened: the queue waits on the client")
        ch = chain("the proof chain after opening", d1["id"])
        expect(ch["steps"][2]["done"] and not ch["steps"][3]["done"] and ch["sent_by_system"] is False, "opened is not reported sent; the system sent nothing")
        expect(ch["note"] == "Opening Gmail is not proof of sending. Reported sent is an explicit user report, not a delivery receipt.", "the proof chain says so in words")
        http("the reviewer says it was sent unchanged", "post", D(d1["id"], "/send-report"), 201, json={"kind": "sent_unchanged"}, show=lambda b: b["handoff"]["outcome"])
        ch = chain("the proof chain after the report", d1["id"])
        expect(ch["steps"][3]["done"] and ch["steps"][3]["outcome"] == "sent_unchanged", "reported sent: a person's report, recorded")
        http("then reports a bounce", "post", D(d1["id"], "/send-report"), 201, json={"kind": "not_delivered", "note": "mailer-daemon: mailbox full"}, show=lambda b: b["handoff"]["outcome"])
        r = lane("bounced", jid)
        expect((r["lane"], r["tone"], r["exception"]["code"]) == ("not_delivered", "red", "not_delivered"), "not delivered: red, first in the queue")
        q = http("the queue order", "get", Q, 200, show=lambda b: [(x["client"], x["exception"]["code"], x["exception"]["severity"]) for x in b["items"]])
        expect(q["items"][0]["id"] == jid, "a bounce sorts first (severity 0)")
        expect(http("nothing was queued or retried", "get", J("/send-intents"), 200)["items"] == [], "no automatic retry, no system send")
        d2 = http("a new chase", "post", J("/drafts"), 201, json={"checklist_version": ck["checklist_version"]}, show=lambda b: {k: b[k] for k in ("version", "status")})
        r = lane("the new chase waits for approval", jid)
        expect(r["latest_draft"]["id"] == d2["id"] and r["exception"]["code"] in ("not_delivered", "awaiting_approval"), "the queue follows the latest draft")
        ch = chain("the new chase starts unapproved", d2["id"])
        expect(not ch["steps"][1]["done"], "a new version needs its own exact-message approval")
        r = lane("a read-only member reads the queue", jid, "readonly")
        expect(r["id"] == jid, "a read-only member may read it")
        http("another practice cannot read this practice's queue", "get", Q, 404, tok("reviewer", "brindle"))
        http("another practice cannot read the proof chain", "get", D(d1["id"], "/proof-chain"), 404, tok("reviewer", "brindle"))
        http("the review screen", "get", "/review", 200, {}, show=lambda b: b)
        paths = sorted({getattr(x, "path", "") for x in env.app().routes})
        out.append(f"\n# routes containing 'send': {[p for p in paths if 'send' in p.lower()]}")
        out.append(f"# the two M9 routes (both GET, read-only): {[p for p in paths if p.endswith(('/queue', '/proof-chain'))]}")
        key = os.environ.get("GEMINI_API_KEY", "")
        found = int(bool(key) and key in "\n".join(out)); out.append(f"\n# key values found in it: {found}")
        if found: failures.append("a key value appeared in the transcript")
    finally:
        try:
            if env: env.close()
        except Exception: pass
        c.destroy(); shutil.rmtree(work, ignore_errors=True)
    write("lifecycle_transcript.txt", "\n".join(out) + f"\n\n# steps: {steps[0]}; failures: {len(failures)}\n" + "".join(f"#   - {f}\n" for f in failures))
    write("lifecycle.json", {"ok": not failures, "steps": steps[0], "problems": failures})
    print(f"lifecycle: {'PASS' if not failures else 'FAIL'} ({steps[0]} steps)"); [print("  -", f) for f in failures]
    return 1 if failures else 0


def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect)


def ML(name, file, pairs, tests, expect): return dict(name=name, file=file, old=[a for a, _ in pairs], new=[b for _, b in pairs], tests=tests, expect=expect)


QU, AP, JS, RP, HT = "src/api/queue.py", "src/api/app.py", "src/api/static/review/app.js", "src/api/review_pages.py", "src/api/static/review/index.html"
TQ, TU = "tests/test_review_queue.py", "tests/test_review_ui_browser.py"
MUT = [
    # ---- the queue rules
    M("queue: a bounce is not shown first", QU, '    if delivery and delivery.get("not_delivered"): return out("not_delivered", _exception("not_delivered"))\n', "\n", [TQ], ["exactly_one_lane", "every_lane"]),
    M("queue: a stale approval shows as ready to send", QU, 'if status == "approval_stale": return out("needs_decision", _exception("approval_stale"', 'if status == "approval_stale": return out("ready_to_send", _exception("ready_to_send"', [TQ], ["exactly_one_lane"]),
    M("queue: an opened chase still shows as ready to send", QU, 'if outcome in ("handed_off", "sent_unchanged", "sent_changed") or system_send:', "if system_send:", [TQ], ["exactly_one_lane", "every_lane"]),
    M("queue: a 'not sent' report shows as waiting on the client", QU, 'if outcome in ("handed_off", "sent_unchanged", "sent_changed") or system_send:', 'if outcome in ("handed_off", "sent_unchanged", "sent_changed", "not_sent") or system_send:', [TQ], ["exactly_one_lane", "every_lane"]),
    M("queue: green for something that is not complete", QU, '"ready_to_send": "neutral", "waiting_on_client"', '"ready_to_send": "green", "waiting_on_client"', [TQ], ["exactly_one_lane", "every_lane"]),
    M("queue: an unreadable document is not a decision", QU, '    if docs.get("could_not_be_read"): return out("needs_decision", _exception("unreadable_document", document=docs["could_not_be_read"][0]))\n', "\n", [TQ], ["exactly_one_lane"]),
    M("queue: a plain review hides a named problem", QU, 'sorted(flagged, key=lambda f: (f[0], SEVERITY[f[1]], f[2]["key"], f[3]["filename"] or "", f[3]["document"]))[0]', 'sorted(flagged, key=lambda f: (f[2]["key"], f[3]["document"]))[0]', [TQ], ["most_specific"]),
    M("queue: a tie is broken by the random document id", QU, 'f[2]["key"], f[3]["filename"] or "", f[3]["document"]))[0]', 'f[2]["key"], f[3]["document"]))[0]', [TQ], ["most_specific"]),
    M("queue: an item waiting only for the reader needs a person", QU, "plain = [it for it in unclear if not it.get(\"question\") and not reading(it)]", "plain = [it for it in unclear if not it.get(\"question\")]", [TQ], ["exactly_one_lane"]),
    M("queue: the due date has no seven days", QU, "    return base + dt.timedelta(days=7)", "    return base", [TQ], ["vat_due_date"]),
    M("queue: the month-end rule is lost", QU, "base = dt.date(y, m, last_next if month_end else min(period_end.day, last_next))", "base = dt.date(y, m, min(period_end.day, last_next))", [TQ], ["vat_due_date"]),
    M("queue: the due date does not order the queue", QU, '    return (row["exception"]["severity"], due, -(row.get("age_days") or 0)', '    return (row["exception"]["severity"], -(row.get("age_days") or 0), due', [TQ], ["sort_order"]),
    # ---- the two read-only endpoints
    M("api: the queue needs a write role (a read-only member is refused)", AP, "        out, now = [], dt.datetime.now(dt.timezone.utc)\n        with tenant(p, tid) as cur:", "        out, now = [], dt.datetime.now(dt.timezone.utc)\n        with tenant(p, tid, \"write\") as cur:", [TQ], ["write_nothing"]),
    M("api: an old approval still reads as valid after an edit", AP, '"valid": st["status"] == "approved",', '"valid": True,', [TQ], ["breaks_the_chain"]),
    M("api: a 'not sent' report reads as reported sent", AP, 'sent = [r_ for r_ in reports if r_["kind"] in ("sent_unchanged", "sent_changed")]', "sent = reports", [TQ], ["proof_chain_of_one"]),
    # ---- the screen
    M("ui: Gmail is offered before approval", JS, 'h("button", { type: "button", disabled: true, "aria-disabled": "true", "data-gmail": "draft" }, "Open in Gmail"),\n        h("button", { type: "button", class: "primary", "data-verb": "approve"',
      'h("button", { type: "button", disabled: false, "data-gmail": "draft" }, "Open in Gmail"),\n        h("button", { type: "button", class: "primary", "data-verb": "approve"', [TU], ["gmail_unlocks_only"]),
    M("ui: the queue preview unlocks Gmail without an approval", JS, 'disabled: !approved || DEMO, "aria-disabled": String(!approved || DEMO), "data-gmail": "preview"', 'disabled: DEMO, "data-gmail": "preview"', [TU], ["only_bulk_action"]),
    M("ui: the Gmail tab can reach back to the screen", JS, 'target: "_blank", rel: "noopener noreferrer", class: "go"', 'target: "_blank", rel: "opener", class: "go"', [TU], ["gmail_unlocks_only"]),
    M("ui: document text is inserted as HTML", JS, 'else if (k === "text") e.textContent = v;', 'else if (k === "text") e.innerHTML = v;', [TU], ["document_text_is_text", "cannot_reach_a_send"]),
    M("ui: a spreadsheet formula is exported as a formula", JS, "if (/^[=+\\-@\\t\\r]/.test(s)) s = \"'\" + s;", "", [TU], ["only_bulk_action"]),
    M("ui: a read-only member is offered decisions", JS, '    if (S.role !== "read_only") return;\n    for (const el', '    return;\n    for (const el', [TU], ["read_only_member"]),
    M("ui: a too-short reason is accepted", JS, 'const input = h("input", { type: "text", id, required: true, minlength: "3", maxlength: "500", autocomplete: "off" });',
      'const input = h("input", { type: "text", id, maxlength: "500", autocomplete: "off" });', [TU], ["required_reason"]),
    M("ui: Clients opens the old staff board again", HT, '<a href="#/clients" data-nav="clients">', '<a href="/staff#/board" data-nav="clients">', [TU], ["clients_render"]),
    M("ui: the queue's client file is the old staff page", JS, 'href: "#/clients/" + r.client_id }, "Open client file")', 'href: "/staff#/job/" + r.id }, "Open client file")', [TU], ["clients_render"]),
    M("ui: an age of zero reads as 0d", JS, ': r.age_days === 0 ? "new today"', ': r.age_days === 0 ? "0d"', [TU], ["age_is_shown"]),
    M("queue: age counts from any activity", QU, "    since = events.get(event)\n", '    since = events.get("last_activity")\n', [TQ], ["age_counts_from", "needs_a_person_is_the_exception"]),
    M("api: a document finding's age ignores the document", AP, "(SELECT created_at FROM mda.uploads WHERE tenant_id = %s AND id = %s),", "(SELECT NULL::timestamptz WHERE %s IS NOT NULL OR %s IS NULL),", [TQ, TU], ["needs_a_person_is_the_exception", "age_is_shown"]),
    M("ui: the CSP allows inline script", RP, "CSP = (\"default-src 'none'; script-src 'self';", "CSP = (\"default-src 'none'; script-src 'self' 'unsafe-inline';", [TU], ["csp_holds"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    import m4_audit as m4
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M9_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M9_NEG_WORKERS", "3"))) as ex: results = list(ex.map(m4._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m9: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("src/api/queue.py", "src/api/review_pages.py", "src/api/static/review/index.html", "src/api/static/review/app.js", "src/api/static/review/app.css",
              "docs/milestones/M9.md", "docs/milestones/M9_PLAN.md",
              *[f"src/api/static/review/fonts/{n}.LICENSE.txt" for n in ("ibm-plex-sans", "source-serif-4", "ibm-plex-mono")],
              *[f"artifacts/milestones/M9/{n}" for n in (*JUNIT, "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt", "browser/axe_results.json", "demo_dense_check.json")]): need(p)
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
    shots = {p.stem for p in (EVID / "browser" / "screenshots").glob("*.png")}
    for s in ("review-queue", "review-clients", "review-evidence", "review-draft-pending", "review-draft-approved"):
        if not {f"{s}-phone", f"{s}-desktop"} <= shots: problems.append(f"screenshots of {s} at both widths are missing")
    dense = json.loads((EVID / "demo_dense_check.json").read_text())
    if not dense.get("ok") or any(dense["counts"].get(g, 0) < 1 for g in ("not_delivered", "needs_decision", "ready_to_send", "waiting_on_client", "being_read", "complete")):
        problems.append("the dense demo check does not show every lane")
    if dense.get("jobs_total") != 20 or dense.get("runs") != 2 or not dense.get("second_run_identical") or any("[" in t or t.startswith("Year end") for t in dense.get("titles", [])):
        problems.append("the dense demo does not show exactly its twenty jobs on two runs in a row")
    if len({v[2] for v in dense.get("plans", {}).values()}) < 5: problems.append("the dense demo's ages do not vary")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("wrong_period", "awaiting_approval", "ready_to_send", "waiting_on_client", "not_delivered", "reading the queue wrote nothing (every table's row count unchanged): ok",
                 "Opening Gmail is not proof of sending.", "key values found in it: 0", "The system sends nothing", "the draft quotes no document text"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_review_\w+\.py::(\w+)", status))
    if len(cited) < 10: problems.append(f"docs/STATUS.md cites {len(cited)} M9 test ids (expected at least 10)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m9 = (ROOT / "docs/milestones/M9.md").read_text()
    for h in ("## Five-line founder summary", "## What is real and what is not", "## New read-only endpoints", "## Differences from the mockups", "## Known gaps", "## Verified", "## Human acceptance still to do"):
        if h not in m9: problems.append(f"docs/milestones/M9.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,10})", m9)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if re.search(r"(?i)\b(deployed|in production|live for)\b", m9.replace("not deployed", "")): problems.append("docs/milestones/M9.md claims a deployment")
    if "ADR-015" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-015 is missing from docs/DECISIONS.md")
    readme = (ROOT / "README.md").read_text()
    if "make verify-m9" not in readme or "--dense" not in readme or "/review" not in readme: problems.append("README.md does not document make verify-m9, --dense and /review")
    for p in EVID.rglob("*"):
        if p.is_file() and p.suffix != ".png" and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|Bearer ey|token=ey", p.read_text(errors="ignore")):
            problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def cmd_demo_check(a):
    """Run the dense demo's own check (scripts/demo.py --check --dense) and keep its JSON as evidence."""
    import subprocess
    runs = []
    for n in (1, 2):                                       # twice: each run must show exactly the same twenty jobs, whatever ran before
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo.py"), "--check", "--dense", "--port", os.environ.get("M9_DEMO_PORT", "8799")], capture_output=True, text=True, timeout=1500)
        text = r.stdout
        try: j = json.loads(text[text.index("{"):])
        except ValueError: j = {"ok": False, "stdout_tail": text[-2000:], "stderr_tail": r.stderr[-2000:]}
        j["exit_code"] = r.returncode; runs.append(j)
    first, second = runs
    same = all(first.get(k) == second.get(k) for k in ("jobs_total", "titles", "counts", "plans", "base"))
    ok = all(x["exit_code"] == 0 and x.get("ok") for x in runs) and same and first.get("jobs_total") == 20
    write("demo_dense_check.json", {**first, "ok": ok, "runs": 2, "second_run_identical": same, "second_run_exit_code": second["exit_code"]})
    print("demo-check (dense, run twice):", "PASS" if ok else "FAIL", first.get("jobs_total"), json.dumps(first.get("counts")), "identical" if same else "DIFFERENT")
    return 0 if ok else 1


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m9:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "demo-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "demo-check": cmd_demo_check, "verify": cmd_verify}[a.cmd](a))
